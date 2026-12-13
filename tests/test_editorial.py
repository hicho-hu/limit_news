from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from limit_news.config import Settings
from limit_news.db import make_engine
from limit_news.editorial import (
    content_blocks,
    create_editorial,
    discover_topics,
    restyle_editorial,
    revise_editorial,
    run_editorial,
    source_bundle,
    validate_report,
    write_with_model,
)
from limit_news.models import Base, EditorialArticle, NewsArticle, NewsSource, utcnow
from limit_news.web import create_app
from limit_news.wechat import WeChatPublisher, WeChatUncertain, publication_fingerprint


@pytest.fixture
def editorial_setup(tmp_path, monkeypatch):
    settings = replace(
        Settings.load(),
        data_dir=tmp_path / "data",
        export_dir=tmp_path / "exports",
        editorial_api_key="",
        editorial_min_chars=200,
        editorial_max_chars=2000,
    )
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    titles = [
        "Federal Reserve raises interest rates at meeting",
        "Fed hikes interest rate as inflation stays high",
        "Federal Reserve hikes rates to target inflation",
    ]
    additions = [
        "Economic reporters discuss household spending and future policy expectations in the latest decision.",
        "Market correspondents focus on the press conference and what investors had already anticipated.",
        "The wider political setting and price pressure provide a different context for this development.",
    ]
    with Session(engine) as session, session.begin():
        for i in range(3):
            source = NewsSource(
                key=["bbc_business", "cnbc_top", "guardian_business"][i],
                name=["BBC·商业", "CNBC·要闻", "卫报·商业"][i],
                feed_url=f"https://publisher{i}.example/rss",
                homepage=f"https://publisher{i}.example",
                language="en",
                category="finance",
            )
            session.add(source)
            session.flush()
            content = (
                "The central bank increased interest rates. Price stability remains a policy objective. Officials discussed the decision at a press conference. "
                + additions[i]
            )
            session.add(
                NewsArticle(
                    id=i + 1,
                    source_id=source.id,
                    canonical_url=f"https://publisher{i}.example/news",
                    url_hash=str(i),
                    title_original=titles[i],
                    summary_original=content,
                    content_original=content,
                    original_language="en",
                    content_kind="article_text",
                    content_hash=str(i),
                    published_at=utcnow() - timedelta(minutes=i + 1),
                    relevance_score=20,
                    matched_keywords=[],
                    market_tags=[],
                    entities=[],
                    impact_evidence={},
                )
            )
    bundle, _ = source_bundle(settings, engine, [1, 2, 3], fetch=False)
    paragraph = "我们将新闻事实和条件性分析分开核对，不把一次政策变化机械地等同于所有企业都会受到相同影响。理解相关报道还需要比较各媒体的观察角度，并保持结论可以被后续公开信息检验。"
    facts = [
        {
            "text": "央行提高了政策利率。",
            "evidence": [
                {"source_id": "S1", "quote": "The central bank increased interest rates."},
                {"source_id": "S2", "quote": "The central bank increased interest rates."},
            ],
        },
        {
            "text": "报道提到了价格稳定目标。",
            "evidence": [
                {"source_id": "S2", "quote": "Price stability remains a policy objective."},
                {"source_id": "S3", "quote": "Price stability remains a policy objective."},
            ],
        },
        {
            "text": "决议后举行了新闻发布会。",
            "evidence": [
                {"source_id": "S1", "quote": "Officials discussed the decision at a press conference."},
                {"source_id": "S3", "quote": "Officials discussed the decision at a press conference."},
            ],
        },
    ]
    report = {
        "title": "从三家报道理解政策变化",
        "summary": "区分已核对事实、媒体侧重点和条件性分析。",
        "lead": {"text": paragraph, "sources": ["S1", "S2", "S3"]},
        "facts": facts,
        "differences": [{"point": "各来源呈现不同观察角度。", "sources": ["S1", "S2", "S3"]}],
        "sections": [
            {"heading": heading, "kind": kind, "paragraphs": [{"text": paragraph, "sources": ["S1", "S2", "S3"]}]}
            for heading, kind in [("共同事实", "facts"), ("最新进展", "facts"), ("各方动态", "facts")]
        ],
        "closing": {
            "summary": {"text": "此次政策变化仍围绕价格稳定目标。", "sources": ["S1", "S2"]},
            "bullish": [{"text": "若通胀回落，预期可能改善。", "sources": ["S1", "S3"]}],
            "bearish": [{"text": "若融资条件收紧，估值可能承压。", "sources": ["S1", "S2"]}],
            "outlook": {"text": "后续仍需观察经济数据与政策沟通。", "sources": ["S2", "S3"]},
        },
        "transmission": ["政策变化", "融资条件", "经营与估值"],
    }

    def photos(settings, engine, directory, sources):
        directory.mkdir(parents=True, exist_ok=True)
        assets = []
        for i, name in enumerate(["cover.jpg", "facts.jpg", "transmission.jpg"]):
            path = directory / name
            Image.new("RGB", (120, 70), ["navy", "white", "lightblue"][i]).save(path)
            assets.append(
                {
                    "file": "assets/" + name,
                    "caption": f"图片：Photographer {i}",
                    "role": "source_photo",
                    "origin": "source_article",
                    "rights": "source_unverified",
                    "source_id": sources[i]["source_id"],
                    "source_article_id": sources[i]["article_id"],
                    "source_page": sources[i]["url"],
                    "source_url": f"https://images.example/photo-{i}.jpg",
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            )
        return assets

    monkeypatch.setattr("limit_news.editorial.collect_source_photos", photos)
    yield settings, engine, bundle, report
    engine.dispose()


def test_discovers_three_independent_reports_about_same_event(editorial_setup):
    settings, engine, _, _ = editorial_setup
    groups = discover_topics(settings, engine)
    assert any(set(group["article_ids"]) == {1, 2, 3} for group in groups)


def test_bundle_rejects_same_publisher_and_stale_news(editorial_setup):
    settings, engine, _, _ = editorial_setup
    with Session(engine) as session, session.begin():
        session.get(NewsArticle, 3).published_at = utcnow() - timedelta(days=4)
    with pytest.raises(ValueError, match="时效"):
        source_bundle(settings, engine, [1, 2, 3], fetch=False)
    with Session(engine) as session, session.begin():
        session.get(NewsArticle, 3).source_id = session.get(NewsArticle, 1).source_id
    with pytest.raises(ValueError, match="独立媒体"):
        source_bundle(settings, engine, [1, 2, 3], fetch=False)


@pytest.mark.parametrize(
    "change,match",
    [
        ("number", "没有的数字"),
        ("citation", "来源编号"),
        ("quote", "证据短句"),
        ("copy", "连续文字"),
        ("length", "长度"),
        ("no_closing", "文末须包含"),
        ("closing_number", "没有的数字"),
        ("body_analysis", "分析集中在文末"),
    ],
)
def test_editorial_checks_reject_unsupported_or_copied_content(editorial_setup, change, match):
    settings, _, bundle, original = editorial_setup
    report = copy.deepcopy(original)
    if change == "number":
        report["facts"][0]["text"] = "利率提高至9999%。"
    elif change == "citation":
        report["lead"]["sources"] = ["S999"]
    elif change == "quote":
        report["facts"][0]["evidence"][0]["quote"] = "This claim was never present in the actual source."
    elif change == "copy":
        report["lead"]["text"] = bundle["sources"][0]["content"]
    elif change == "length":
        report["lead"]["text"] = "短"
        report["sections"] = report["sections"][:3]
        settings = replace(settings, editorial_min_chars=1500)
    elif change == "no_closing":
        report.pop("closing")
    elif change == "closing_number":
        report["closing"]["outlook"]["text"] = "市场将上涨9999%。"
    elif change == "body_analysis":
        report["sections"][0]["kind"] = "analysis"
    with pytest.raises(ValueError, match=match):
        validate_report(settings, bundle, report)


def test_generate_persists_original_article_with_source_photos_and_clean_public_body(editorial_setup):
    settings, engine, bundle, report = editorial_setup
    result = create_editorial(settings, engine, bundle, report, model="test-model")
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert manifest["kind"] == "editorial" and len(manifest["assets"]) == 3
    assert manifest["payload"]["content"].count("{{ASSET_") == 3
    assert all(asset["rights"] == "source_unverified" for asset in manifest["assets"])
    assert all(asset["origin"] == "source_article" for asset in manifest["assets"])
    content = manifest["payload"]["content"]
    assert "报道来源与核对说明" not in content and "[S1" not in content and "查看报道原文" not in content
    assert "Photographer 0" in content and not manifest["payload"]["content_source_url"]
    blocks = content_blocks(report, manifest["assets"])
    assert blocks[0]["type"] == "paragraph" and blocks[-1]["type"] == "notice"
    assert all(label in content for label in ("精简总结", "潜在利好", "潜在利空", "趋势看法"))
    from bs4 import BeautifulSoup

    notice = BeautifulSoup(content, "html.parser").find("strong", string=lambda v: v and "不涉及投资建议" in v)
    assert notice and "color:#c62828" in notice["style"] and "font-weight:700" in notice["style"]
    image_positions = [i for i, block in enumerate(blocks) if block["type"] == "image"]
    assert len(image_positions) == 3 and all(b - a > 1 for a, b in zip(image_positions, image_positions[1:]))
    assert create_editorial(settings, engine, bundle, report, model="test-model")["reused"]
    with Session(engine) as session:
        assert session.scalar(select(func.count(EditorialArticle.id))) == 1
        assert len(session.get(EditorialArticle, result["id"]).sources) == 3
    client = create_app(settings, engine).test_client()
    response = client.get(f"/editorials/{result['id']}")
    assert response.status_code == 200 and "本地来源与核对记录".encode() in response.data
    assert client.get(f"/editorials/{result['id']}/images/0").mimetype == "image/jpeg"
    assert client.get(f"/editorials/{result['id']}/images/999").status_code == 404


def test_revision_reuses_photos_updates_saved_body_and_keeps_old_artifacts(editorial_setup, tmp_path):
    settings, engine, bundle, report = editorial_setup
    first = create_editorial(settings, engine, bundle, report, model="test")
    old_manifest = Path(first["manifest"])
    old_bytes = old_manifest.read_bytes()
    changed = copy.deepcopy(report)
    changed["title"] = "政策新闻汇总与市场观察"
    changed["closing"]["outlook"]["text"] = "后续可能更加关注通胀与经营数据的变化。"
    path = tmp_path / "revision.json"
    path.write_text(json.dumps(changed, ensure_ascii=False))
    result = revise_editorial(settings, engine, first["id"], path)
    assert result["id"] == first["id"] and result["images"] == 3
    assert old_manifest.read_bytes() == old_bytes
    new = json.loads(Path(result["manifest"]).read_text())
    old = json.loads(old_bytes)
    assert new["previous_manifest"] == str(old_manifest) and new["assets"] == old["assets"]
    for asset in new["assets"]:
        assert (Path(result["manifest"]).parent / asset["file"]).read_bytes() == (
            old_manifest.parent / asset["file"]
        ).read_bytes()
    with Session(engine) as session:
        row = session.get(EditorialArticle, result["id"])
        assert row.report == changed and row.title == changed["title"] and row.model == "reviewed_revision"


def test_model_key_is_required_without_silent_placeholder_article(editorial_setup, monkeypatch):
    settings, _, bundle, _ = editorial_setup
    settings = replace(settings, editorial_api_base="https://api.example.com/v1", editorial_api_key="")
    monkeypatch.setattr(
        "limit_news.editorial.requests.post", lambda *a, **k: pytest.fail("should not call a paid API without a key")
    )
    with pytest.raises(ValueError, match="EDITOR_API_KEY"):
        write_with_model(settings, bundle)


def test_reprinted_copies_are_not_counted_as_independent_material(editorial_setup):
    settings, engine, _, _ = editorial_setup
    repeated = "The central bank policy statement discusses interest rates and inflation expectations. " * 20
    with Session(engine) as session, session.begin():
        for article_id in [1, 2]:
            row = session.get(NewsArticle, article_id)
            row.content_original = repeated
    with pytest.raises(ValueError, match="高度重复"):
        source_bundle(settings, engine, [1, 2, 3], fetch=False)


def test_configured_model_generates_validated_article_through_pipeline(editorial_setup, monkeypatch):
    from types import SimpleNamespace

    settings, engine, _, report = editorial_setup
    settings = replace(
        settings,
        editorial_api_base="https://model.example/v1",
        editorial_api_key="test-key",
        editorial_model="test-model",
    )

    def post(url, **kwargs):
        assert url == "https://model.example/v1/chat/completions"
        supplied = json.loads(kwargs["json"]["messages"][1]["content"])
        assert len(supplied["sources"]) == 3
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(report, ensure_ascii=False)}}]
            },
            close=lambda: None,
        )

    monkeypatch.setattr("limit_news.editorial.requests.post", post)
    result = run_editorial(settings, engine, article_ids=[1, 2, 3], fetch=False)
    assert result["sources"] == 3 and result["images"] == 3 and result["model"] == "test-model"


def test_original_draft_uploads_all_images_and_never_marks_source_news_published(editorial_setup):
    settings, engine, bundle, report = editorial_setup
    result = create_editorial(settings, engine, bundle, report, model="test-model")

    class Client:
        app_id = "wx-test"

        def __init__(self):
            self.uploads = 0
            self.submits = 0
            self.payload = None

        def token(self):
            return "test-token"

        def upload_cover(self, path):
            return "cover-id"

        def upload_inline_image(self, path):
            self.uploads += 1
            return f"https://mmbiz.qpic.cn/image-{self.uploads}.jpg"

        def request(self, endpoint, *, payload):
            if endpoint == "draft/add":
                self.payload = payload["articles"][0]
                return {"media_id": "draft-id"}
            if endpoint == "draft/get":
                return {"news_item": [self.payload]}
            if endpoint == "draft/update":
                self.payload = payload["articles"]
                return {"errcode": 0}
            if endpoint == "freepublish/submit":
                self.submits += 1
                return {"publish_id": "publish-id"}
            if endpoint == "freepublish/get":
                return {
                    "publish_status": 0,
                    "article_id": "published-id",
                    "article_detail": {"item_list": [{"article_url": "https://mp.weixin.qq.com/s/test"}]},
                }
            raise AssertionError(endpoint)

    client = Client()
    publisher = WeChatPublisher(settings, engine, client)
    assert publisher.publish(result["manifest"], draft_only=True)["status"] == "draft_created"
    assert client.uploads == 3 and client.submits == 0 and "{{ASSET_" not in client.payload["content"]
    assert publisher.publish(result["manifest"], wait_seconds=0)["status"] == "published"
    assert client.submits == 1 and client.uploads == 3
    with Session(engine) as session:
        assert session.get(EditorialArticle, result["id"]).published_to_wechat_at is not None
        assert session.get(NewsArticle, result["id"]).published_to_wechat_at is None


@pytest.mark.parametrize("scenario", ["success", "timeout", "manual_edit", "published", "missing"])
def test_restyle_updates_same_draft_and_reconciles_uncertain_updates(editorial_setup, monkeypatch, scenario):
    import limit_news.editorial as editorial

    settings, engine, bundle, report = editorial_setup
    first = create_editorial(settings, engine, bundle, report, model="test")

    class Client:
        app_id = "wx-revision"
        payload = None
        adds = updates = uploads = 0
        missing_reported = False

        def token(self):
            return "test"

        def upload_cover(self, path):
            return "cover"

        def upload_inline_image(self, path):
            self.uploads += 1
            return f"https://mmbiz.qpic.cn/img-{self.uploads}"

        def request(self, endpoint, *, payload):
            if endpoint == "draft/add":
                self.adds += 1
                self.payload = copy.deepcopy(payload["articles"][0])
                return {"media_id": "same-draft"}
            if endpoint == "draft/get":
                if scenario == "missing" and self.uploads > 3 and not self.missing_reported:
                    from limit_news.wechat import WeChatError

                    self.missing_reported = True
                    raise WeChatError(40007, "invalid media_id")
                return {"news_item": [self.payload]}
            if endpoint == "draft/update":
                self.updates += 1
                assert payload["media_id"] == "same-draft"
                self.payload = copy.deepcopy(payload["articles"])
                if scenario == "timeout" and self.updates == 1:
                    raise WeChatUncertain("response lost after update")
                return {"errcode": 0}
            pytest.fail(f"unexpected API call: {endpoint}")

    client = Client()
    publisher = WeChatPublisher(settings, engine, client)
    publisher.publish(first["manifest"], draft_only=True)
    original_collector = editorial.collect_source_photos

    def revised_photos(*args, **kwargs):
        assets = original_collector(*args, **kwargs)
        # Even when the caption/body remains identical, changing photo bytes creates a revision.
        path = args[2] / Path(assets[0]["file"]).name
        Image.new("RGB", (120, 70), "green").save(path)
        assets[0]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        return assets

    monkeypatch.setattr(editorial, "collect_source_photos", revised_photos)
    second = restyle_editorial(settings, engine, first["id"])
    old = json.loads(Path(first["manifest"]).read_text())
    new = json.loads(Path(second["manifest"]).read_text())
    assert old["payload"] == new["payload"] and old["fingerprint"] != new["fingerprint"]
    assert publication_fingerprint(new) == new["fingerprint"]
    if scenario == "manual_edit":
        client.payload["content"] += "<p>后台人工修改</p>"
        with pytest.raises(ValueError, match="未覆盖"):
            publisher.publish(second["manifest"], draft_only=True)
        assert client.updates == 0 and client.adds == 1
        return
    if scenario == "published":
        journal = publisher.journal_path(old)
        state = json.loads(journal.read_text())
        state["publish_id"] = "already-submitted"
        journal.write_text(json.dumps(state))
        with pytest.raises(ValueError, match="不能覆盖"):
            publisher.publish(second["manifest"], draft_only=True)
        assert client.updates == 0 and client.adds == 1
        return
    if scenario == "timeout":
        with pytest.raises(WeChatUncertain):
            publisher.publish(second["manifest"], draft_only=True)
    result = publisher.publish(second["manifest"], draft_only=True)
    assert result["draft_media_id"] == "same-draft" and result["status"] == "draft_created"
    publisher.publish(second["manifest"], draft_only=True)
    assert client.adds == (2 if scenario == "missing" else 1)
    assert client.updates == (0 if scenario == "missing" else 1)
    with Session(engine) as session:
        assert session.get(EditorialArticle, first["id"]).published_to_wechat_at is None


def test_original_photo_pipeline_saves_bytes_and_provenance_and_deduplicates(editorial_setup, monkeypatch, tmp_path):
    import io
    import random
    from types import SimpleNamespace

    from PIL import ImageDraw

    import limit_news.editorial_images as photos

    settings, engine, bundle, _ = editorial_setup
    payloads = {}
    for i in range(3):
        picture = Image.new("RGB", (600, 350), "white")
        draw = ImageDraw.Draw(picture)
        rng = random.Random(i)
        for _ in range(25):
            x, y = rng.randrange(550), rng.randrange(300)
            draw.rectangle((x, y, x + 50, y + 50), fill=rng.choice(["red", "blue", "black"]))
        stream = io.BytesIO()
        picture.save(stream, "PNG")
        payloads[f"https://photo.example/{i}.png"] = stream.getvalue()

    class Client:
        def __init__(self, settings):
            pass

        def allowed(self, url):
            return True

        def get(self, url, **kwargs):
            return SimpleNamespace(content=payloads[url], headers={})

        def close(self):
            pass

    def enrich(candidate, config, client):
        i = int(candidate.url.split("publisher")[1][0])
        candidate.images = [
            {"url": f"https://photo.example/{i}.png", "caption": "original caption", "credit": "Photographer/AP"}
        ]
        return candidate

    monkeypatch.setattr(photos, "HttpClient", Client)
    monkeypatch.setattr(photos, "enrich_article", enrich)
    directory = tmp_path / "assets"
    assets = photos.collect_source_photos(settings, engine, directory, bundle["sources"])
    assert len(assets) == 3
    for asset in assets:
        raw = settings.data_dir / asset["original_file"]
        assert raw.read_bytes() == payloads[asset["source_url"]]
        assert asset["rights"] == "source_unverified" and asset["credit"] == "Photographer/AP"
        assert Image.open(directory / Path(asset["file"]).name).format == "JPEG"
    # Identical pictures hosted under different URLs must not be repeated.
    payloads["https://photo.example/1.png"] = payloads["https://photo.example/0.png"]
    payloads["https://photo.example/2.png"] = payloads["https://photo.example/0.png"]
    with pytest.raises(ValueError, match="未用自制图替代"):
        photos.collect_source_photos(settings, engine, tmp_path / "dedup", bundle["sources"])


def test_article_photo_uses_large_rendition_and_keeps_photographer_credit():
    from bs4 import BeautifulSoup

    from limit_news.feeds import image_from_tag

    soup = BeautifulSoup(
        '<figure><picture><source srcset="/small.jpg 320w, /large.jpg 1600w"><img src="/tiny.jpg" alt="Policy meeting"></picture><figcaption>A meeting. Photograph: Person/AP</figcaption></figure>',
        "html.parser",
    )
    photo = image_from_tag(soup.img, "https://publisher.example/news")
    assert photo["url"] == "https://publisher.example/large.jpg"
    assert photo["credit"] == "Person/AP" and "A meeting" in photo["caption"]


def test_photo_extraction_ignores_recommendations_and_keeps_lazy_photo_credit():
    from types import SimpleNamespace

    from limit_news.feeds import ArticleCandidate, enrich_article

    class Client:
        def __init__(self, body):
            self.body = body.encode()

        def allowed(self, url):
            return True

        def get(self, *args, **kwargs):
            return SimpleNamespace(content=self.body)

    def extract(body):
        candidate = ArticleCandidate("https://publisher.example/news", "Title", "", "", "en", "rss_summary", None, "")
        return enrich_article(candidate, {"fetch_fulltext": True, "article_hosts": ["publisher.example"]}, Client(body))

    candidate = extract(
        '<meta property="og:image" content="https://images.example/main.jpg"><article><p>News body.</p><div data-testid="promo"><img src="https://images.example/unrelated.jpg"></div></article>'
    )
    assert [i["url"] for i in candidate.images] == ["https://images.example/main.jpg"]
    candidate = extract(
        '<meta property="og:image" content="https://images.example/actual-news.jpg"><div class="ArticleBody-articleBody"><p>News body.</p><div data-test="InlineVideo"><img src="https://images.example/stream-now.jpg" alt="STREAM NOW"></div><aside aria-label="newsletter promotion"><img src="https://images.example/signup.jpg"></aside></div>'
    )
    assert [i["url"] for i in candidate.images] == ["https://images.example/actual-news.jpg"]
    candidate = extract(
        '<meta property="og:image" content="https://images.example/12345.jpg"><div class="ArticleBody-articleBody"><div class="InlineImage-imageEmbed" id="ArticleBody-InlineImage-12345"><div class="InlineImage-imageEmbedCaption">The policy meeting.</div><div class="InlineImage-imageEmbedCredit">Person | Getty Images</div></div><p>News body.</p></div>'
    )
    assert candidate.images[0]["credit"] == "Person | Getty Images"
    assert candidate.images[0]["caption"] == "The policy meeting."
    from bs4 import BeautifulSoup

    from limit_news.feeds import image_from_tag

    soup = BeautifulSoup(
        '<picture><source srcset="https://images.example/a.jpg?width=700&amp;dpr=2"><source srcset="https://images.example/a.jpg?width=465&amp;dpr=1"><img src="https://images.example/a.jpg?width=465"></picture>',
        "html.parser",
    )
    assert "width=700&dpr=2" in image_from_tag(soup.img, "https://publisher.example/news")["url"]

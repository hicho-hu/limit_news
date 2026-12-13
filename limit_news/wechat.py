"""Prepare and publish one local article through the official WeChat API."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import ROOT
from .models import EditorialArticle, NewsArticle, utcnow

API_ROOT = "https://api.weixin.qq.com/cgi-bin/"


def digest_text(value):
    # 保守按 120 个 UTF-8 字节提交，兼容摘要长度限制不同的接口版本。
    return value.encode("utf-8")[:120].decode("utf-8", errors="ignore").rstrip()


class WeChatError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(f"微信接口 {code}: {message}")


class WeChatUncertain(RuntimeError):
    """A write may have succeeded; callers must not blindly repeat it."""


def private_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    temporary = path.with_suffix(path.suffix + ".part")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
    temporary.chmod(0o600)
    temporary.replace(path)


class WeChatClient:
    def __init__(self, settings, session=None):
        load_dotenv(ROOT / ".env")
        self.app_id = os.getenv("WECHAT_APP_ID", "")
        self.secret = os.getenv("WECHAT_APP_SECRET", "")
        if not self.app_id or not self.secret:
            raise ValueError("请在本地 .env 配置 WECHAT_APP_ID 和 WECHAT_APP_SECRET")
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = settings.user_agent
        if settings.proxy:
            self.session.proxies.update({"http": settings.proxy, "https": settings.proxy})
        self.directory = settings.data_dir / "wechat"
        self.token_file = self.directory / "token.json"
        self.access_token = None
        self.timeout = settings.request_timeout

    def redact(self, message):
        value = str(message)
        for secret in [self.secret, self.access_token]:
            if secret:
                value = value.replace(secret, "[redacted]")
        return value[:500]

    def request(self, endpoint, *, payload=None, files=None, authenticated=True, query=None):
        params = dict(query or {})
        if authenticated:
            params["access_token"] = self.token()
        body = (
            {"files": files}
            if files is not None
            else {
                "data": json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"),
                "headers": {"Content-Type": "application/json; charset=utf-8"},
            }
        )
        try:
            response = self.session.post(
                API_ROOT + endpoint,
                params=params,
                **body,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            # Requests 的异常通常带完整 URL，其中有 token；不转发原异常文本。
            raise WeChatUncertain(f"{endpoint} 请求结果未确认（{type(exc).__name__}），未自动重试") from None
        try:
            if response.status_code != 200:
                raise WeChatUncertain(f"{endpoint} 返回 HTTP {response.status_code}，未自动重试")
            try:
                # 部分微信响应标为 text/plain，Requests 会误判为 Latin-1。
                response.encoding = "utf-8"
                data = response.json()
            except ValueError:
                raise WeChatUncertain(f"{endpoint} 返回非 JSON 响应，结果未确认") from None
            if not isinstance(data, dict):
                raise WeChatUncertain(f"{endpoint} 返回格式异常，结果未确认")
            code = data.get("errcode", 0)
            if code:
                raise WeChatError(code, self.redact(data.get("errmsg", "未知错误")))
            return data
        finally:
            response.close()

    def token(self):
        if self.access_token:
            return self.access_token
        if self.token_file.is_file():
            try:
                cached = json.loads(self.token_file.read_text(encoding="utf-8"))
                if cached["appid"] == self.app_id and cached["expires_at"] > time.time():
                    self.access_token = cached["access_token"]
                    return self.access_token
            except (ValueError, KeyError, TypeError):
                pass
        data = self.request(
            "stable_token",
            payload={
                "grant_type": "client_credential",
                "appid": self.app_id,
                "secret": self.secret,
                "force_refresh": False,
            },
            authenticated=False,
        )
        if not data.get("access_token"):
            raise WeChatError("missing_token", "未取得访问凭据")
        self.access_token = data["access_token"]
        private_json(
            self.token_file,
            {
                "appid": self.app_id,
                "access_token": self.access_token,
                "expires_at": time.time() + max(0, int(data.get("expires_in", 7200)) - 300),
            },
        )
        return self.access_token

    def check(self):
        self.token()
        result = {"authenticated": True, "appid": self.app_id}
        for name, endpoint, payload in [
            ("drafts", "draft/count", {}),
            ("publishing", "freepublish/batchget", {"offset": 0, "count": 1, "no_content": 1}),
        ]:
            try:
                self.request(endpoint, payload=payload)
                result[name] = "available"
            except WeChatError as exc:
                result[name] = {"errcode": exc.code, "message": str(exc)}
        return result

    def upload_cover(self, path):
        with Path(path).open("rb") as handle:
            data = self.request(
                "material/add_material", files={"media": ("cover.jpg", handle, "image/jpeg")}, query={"type": "image"}
            )
        if not data.get("media_id"):
            raise WeChatUncertain("封面上传未返回素材 ID，请先检查素材库")
        return data["media_id"]

    def upload_inline_image(self, path):
        with Path(path).open("rb") as handle:
            data = self.request("media/uploadimg", files={"media": ("cover.jpg", handle, "image/jpeg")})
        url = data.get("url", "")
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not (parsed.hostname or "").endswith(".qpic.cn"):
            raise WeChatUncertain("图片上传未返回微信图片地址，请检查素材库")
        return url

    def close(self):
        self.session.close()


def draw_cover(title, path):
    candidates = [
        os.getenv("WECHAT_COVER_FONT", ""),
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    font_path = next((item for item in candidates if item and Path(item).is_file()), None)
    if not font_path:
        raise ValueError("没有可用的中文字体，请配置 WECHAT_COVER_FONT")
    picture = Image.new("RGB", (900, 383), "#203d68")
    draw = ImageDraw.Draw(picture)
    title_font = ImageFont.truetype(font_path, 49)
    small_font = ImageFont.truetype(font_path, 24)
    draw.text((54, 36), "行业新闻  /  公开报道整理", font=small_font, fill="#c7d8ef")
    lines = []
    for section in title.replace("：", "：\n").splitlines():
        current = ""
        for char in section:
            if draw.textlength(current + char, font=title_font) > 790 and current:
                lines.append(current)
                current = char
            else:
                current += char
        if current:
            lines.append(current)
    if len(lines) > 3:
        raise ValueError("标题过长，请缩短到适合封面的长度")
    for i, line in enumerate(lines):
        draw.text((54, 112 + i * 65), line, font=title_font, fill="white")
    draw.line((54, 330, 846, 330), fill="#5c769b", width=2)
    picture.save(path, format="JPEG", quality=90, optimize=True)


def prepare_article(settings, engine, *, article_id=None, title=None, body_file=None):
    query = select(NewsArticle).where(
        NewsArticle.translation_status.in_(["translated", "not_required"]),
        NewsArticle.review_status != "rejected",
        NewsArticle.published_to_wechat_at.is_(None),
    )
    if article_id:
        query = query.where(NewsArticle.id == article_id)
    query = query.order_by(
        func.coalesce(NewsArticle.published_at, NewsArticle.fetched_at).desc(), NewsArticle.id.desc()
    )
    with Session(engine) as session:
        article = session.scalar(query.limit(1))
        if article is None:
            raise ValueError("没有符合条件的未发布中文新闻")
        selected_title = title or article.title_zh
        if not selected_title or len(selected_title) > 32:
            raise ValueError("公众号标题必须在 1–32 个字符之间，可通过 --title 指定")
        body = Path(body_file).read_text(encoding="utf-8") if body_file else (article.summary_zh or "")
        body = body.strip()
        if not body:
            raise ValueError("请通过 --body-file 指定整理后的中文正文")
        content = "".join(
            f'<p style="font-size:16px;line-height:1.9;margin:18px 0">{html.escape(p.strip())}</p>'
            for p in body.splitlines()
            if p.strip()
        )
        content += f'<p style="font-size:13px;color:#777;line-height:1.7">来源：{html.escape(article.source.name)}。本文依据公开报道整理；完整内容请点击“阅读原文”。</p>'
        content += '<p style="font-size:13px;color:#777">本文为新闻信息整理，不构成投资建议。</p>'
        content = '<p><img src="{{COVER_URL}}" style="width:100%;height:auto" alt="新闻简报文字封面"></p>' + content
        if len(content) >= 20000 or len(content.encode("utf-8")) >= 1024 * 1024:
            raise ValueError("公众号正文超过接口大小限制")
        payload = {
            "article_type": "news",
            "title": selected_title,
            "digest": digest_text(body.splitlines()[0]),
            "content": content,
            "content_source_url": article.canonical_url,
            "need_open_comment": 0,
            "only_fans_can_comment": 0,
        }
        fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        directory = settings.export_dir / "wechat" / f"article-{article.id}-{fingerprint[:12]}"
        directory.mkdir(parents=True, exist_ok=True)
        cover = directory / "cover.jpg"
        draw_cover(selected_title, cover)
        manifest = {
            "article_id": article.id,
            "source_title": article.title_zh,
            "source": article.source.name,
            "fingerprint": fingerprint,
            "cover": "cover.jpg",
            "payload": payload,
        }
        (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        preview = (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>公众号发布预览</title><body style="max-width:740px;margin:32px auto;padding:0 20px;font-family:system-ui,sans-serif"><h1>'
            + html.escape(selected_title)
            + "</h1>"
            + content.replace("{{COVER_URL}}", "cover.jpg")
            + '<p><a href="'
            + html.escape(article.canonical_url, quote=True)
            + '">阅读原文</a></p></body></html>'
        )
        (directory / "preview.html").write_text(preview, encoding="utf-8")
        return {
            "article_id": article.id,
            "title": selected_title,
            "source": article.source.name,
            "manifest": str(directory / "manifest.json"),
            "preview": str(directory / "preview.html"),
        }


def publication_fingerprint(manifest):
    version = manifest.get("fingerprint_version", 1)
    if version not in {1, 2}:
        raise ValueError("不支持的发布稿版本")
    material = (
        manifest["payload"]
        if version == 1
        else {key: manifest.get(key) for key in ("payload", "assets", "sources", "cover", "kind", "article_id")}
    )
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def emphasized_investment_notice(content):
    soup = BeautifulSoup(content, "html.parser")
    for node in soup.find_all(["strong", "b"]):
        if "不涉及投资建议" not in node.get_text():
            continue
        for parent in [node, node.parent]:
            style = re.sub(r"\s+", "", parent.get("style", "")).lower()
            if re.search(r"(?:^|;)color:(?:#c62828|rgb\(198,40,40\))(?:;|$)", style):
                return True
    return False


def draft_matches(item, payload, *, images=False):
    if item.get("title") != payload["title"] or (item.get("content_source_url") or "") != (
        payload.get("content_source_url") or ""
    ):
        return False
    expected = BeautifulSoup(payload["content"], "html.parser")
    received = BeautifulSoup(item.get("content", ""), "html.parser")
    if "".join(expected.get_text().split()) != "".join(received.get_text().split()):
        return False
    if images:
        # Draft responses use lazy data-src and a 640px rendition of the uploaded original.
        def urls(soup):
            from urllib.parse import urlsplit

            result = []
            for image in soup.find_all("img"):
                url = image.get("data-src") or image.get("src", "")
                parsed = urlsplit(url)
                if (parsed.hostname or "").endswith(".qpic.cn"):
                    result.append((parsed.hostname, re.sub(r"/\d+$", "", parsed.path)))
                else:
                    result.append(re.sub(r"^https?://", "", url))
            return result

        return urls(expected) == urls(received)
    return True


class WeChatPublisher:
    def __init__(self, settings, engine, client):
        self.settings, self.engine, self.client = settings, engine, client

    def journal_path(self, manifest):
        prefix = "editorial-" if manifest.get("kind") == "editorial" else ""
        return (
            self.settings.data_dir
            / "wechat"
            / self.client.app_id
            / f"{prefix}{manifest['article_id']}-{manifest['fingerprint']}.json"
        )

    def inspect(self, manifest_path):
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        journal = self.journal_path(manifest)
        if not journal.is_file():
            return {"status": "not_submitted", "article_id": manifest["article_id"]}
        state = json.loads(journal.read_text(encoding="utf-8"))
        if state.get("status") == "published":
            return state
        if state.get("publish_id"):
            return self.poll(state, journal, 0)
        if state.get("draft_media_id"):
            draft = self.client.request("draft/get", payload={"media_id": state["draft_media_id"]})
            state["draft_info"] = [
                {
                    "title": item.get("title"),
                    "content_source_url": item.get("content_source_url"),
                    "content_characters": len(item.get("content", "")),
                    "images": len(BeautifulSoup(item.get("content", ""), "html.parser").find_all("img")),
                    "digest": item.get("digest"),
                    "investment_notice_red_bold": emphasized_investment_notice(item.get("content", "")),
                }
                for item in draft.get("news_item", [])
            ]
        return state

    def previous_draft(self, manifest):
        previous = manifest.get("previous_manifest")
        seen = set()
        for _ in range(20):
            if not previous:
                return {}
            path = Path(previous).resolve()
            if path in seen or not path.is_relative_to((self.settings.export_dir / "editorial").resolve()):
                raise ValueError("旧版发布稿路径无效")
            seen.add(path)
            old = json.loads(path.read_text(encoding="utf-8"))
            if (old.get("kind"), old["article_id"]) != (
                manifest.get("kind"),
                manifest["article_id"],
            ) or publication_fingerprint(old) != old["fingerprint"]:
                raise ValueError("旧版发布稿与当前文章不一致")
            journal = self.journal_path(old)
            if journal.is_file():
                state = json.loads(journal.read_text(encoding="utf-8"))
                if state.get("publish_id") or state.get("status") != "draft_created":
                    raise ValueError("旧版草稿已有发布请求或写入结果未确认，不能覆盖")
                if state.get("draft_media_id"):
                    return {
                        "draft_media_id": state["draft_media_id"],
                        "revision_base_manifest": str(path),
                        "revision_pending": True,
                    }
            previous = old.get("previous_manifest")
        raise ValueError("旧版发布稿链过长")

    def publish(self, manifest_path, *, wait_seconds=30, draft_only=False):
        manifest_path = Path(manifest_path).resolve()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload = manifest["payload"]
        fingerprint = publication_fingerprint(manifest)
        if fingerprint != manifest["fingerprint"]:
            raise ValueError("发布稿在准备后被修改，请重新生成预览再发布")
        cover = (manifest_path.parent / manifest["cover"]).resolve()
        if not cover.is_relative_to(manifest_path.parent) or not cover.is_file():
            raise ValueError("封面路径无效")
        sources = {source["source_id"]: source for source in manifest.get("sources", [])}
        for asset in manifest.get("assets", []):
            path = (manifest_path.parent / asset["file"]).resolve()
            if (
                not path.is_relative_to(manifest_path.parent)
                or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != asset.get("sha256")
            ):
                raise ValueError("配图文件路径或文件校验不一致")
            if asset.get("rights") == "source_unverified":
                source = sources.get(asset.get("source_id"), {})
                if (
                    asset.get("origin") != "source_article"
                    or not source
                    or source.get("url") != asset.get("source_page")
                    or source.get("article_id") != asset.get("source_article_id")
                ):
                    raise ValueError("原报道配图缺少有效来源记录")
                from .http import public_url

                public_url(asset.get("source_url", ""))
            elif asset.get("rights") != "self_created":
                raise ValueError("配图缺少来源标记")
        journal = self.journal_path(manifest)
        state = (
            json.loads(journal.read_text(encoding="utf-8"))
            if journal.is_file()
            else {
                "article_id": manifest["article_id"],
                "kind": manifest.get("kind", "news"),
                "title": payload["title"],
                "status": "prepared",
            }
        )
        if not journal.is_file() and manifest.get("previous_manifest"):
            state.update(self.previous_draft(manifest))

        def save(status, **values):
            state.update(status=status, **values)
            private_json(journal, state)

        if state["status"] == "published":
            self.mark_published(state["article_id"], state.get("kind", "news"))
            return state
        if state.get("publish_id"):
            return self.poll(state, journal, wait_seconds)
        if state["status"] in {"draft_creation_started", "draft_uncertain", "submit_started", "submit_uncertain"}:
            raise WeChatUncertain("上次写入结果未确认，未重复创建或发布；请先核对公众号后台")
        self.client.token()
        if not state.get("cover_media_id"):
            save("cover_uploading")
            save("cover_uploaded", cover_media_id=self.client.upload_cover(cover))
        if not state.get("cover_url"):
            save("image_uploaded", cover_url=self.client.upload_inline_image(cover))
        uploaded_content = payload["content"].replace("{{COVER_URL}}", html.escape(state["cover_url"], quote=True))
        inline_images = dict(state.get("inline_images", {}))
        for i, asset in enumerate(manifest.get("assets", [])):
            path = (manifest_path.parent / asset["file"]).resolve()
            if str(i) not in inline_images:
                inline_images[str(i)] = state["cover_url"] if path == cover else self.client.upload_inline_image(path)
                save("images_uploaded", inline_images=inline_images)
            uploaded_content = uploaded_content.replace(
                "{{ASSET_" + str(i) + "}}", html.escape(inline_images[str(i)], quote=True)
            )
        if re.search(r"\{\{(?:ASSET_|COVER_URL)", uploaded_content):
            raise ValueError("正文仍存在未上传的配图占位符")
        uploaded_payload = {
            **payload,
            "digest": digest_text(payload.get("digest", "")),
            "thumb_media_id": state["cover_media_id"],
            "content": uploaded_content,
        }
        draft = None
        if state.get("draft_media_id"):
            try:
                draft = self.client.request("draft/get", payload={"media_id": state["draft_media_id"]})
            except WeChatError as exc:
                if exc.code != 40007 or not state.get("revision_pending"):
                    raise
                # A confirmed invalid ID means the old draft is unavailable, not an uncertain write.
                missing_id = state.pop("draft_media_id")
                save("draft_missing", missing_draft_media_id=missing_id, revision_pending=False)
        if not state.get("draft_media_id"):
            save("draft_creation_started")
            try:
                draft = self.client.request("draft/add", payload={"articles": [uploaded_payload]})
                if not draft.get("media_id"):
                    raise WeChatUncertain("创建草稿未返回 media_id，请先检查公众号草稿箱")
            except WeChatUncertain:
                save("draft_uncertain")
                raise
            except WeChatError as exc:
                save("draft_failed", last_error=str(exc))
                raise
            save("draft_created", draft_media_id=draft["media_id"])
            draft = None
        if draft is None:
            draft = self.client.request("draft/get", payload={"media_id": state["draft_media_id"]})
        items = draft.get("news_item", [])
        if state.get("revision_pending"):
            old = json.loads(Path(state["revision_base_manifest"]).read_text(encoding="utf-8"))
            old_state = json.loads(self.journal_path(old).read_text(encoding="utf-8"))
            old_payload = dict(old["payload"])
            old_payload["content"] = old_payload["content"].replace(
                "{{COVER_URL}}", html.escape(old_state.get("cover_url", ""), quote=True)
            )
            for i, url in old_state.get("inline_images", {}).items():
                old_payload["content"] = old_payload["content"].replace(
                    "{{ASSET_" + i + "}}", html.escape(url, quote=True)
                )
            if len(items) != 1:
                raise ValueError("旧版草稿包含多个图文，不能自动覆盖")
            if not draft_matches(items[0], uploaded_payload, images=True):
                if not draft_matches(items[0], old_payload, images=True):
                    raise ValueError("微信草稿已有其他编辑，未覆盖，请先核对草稿")
                save("draft_update_started")
                # On timeout, the next run reads the draft to reconcile before attempting an update.
                self.client.request(
                    "draft/update",
                    payload={"media_id": state["draft_media_id"], "index": 0, "articles": uploaded_payload},
                )
                draft = self.client.request("draft/get", payload={"media_id": state["draft_media_id"]})
                items = draft.get("news_item", [])
        if len(items) == 1 and items[0].get("title") != payload["title"]:
            legacy_title = re.sub(
                r"\\+u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), items[0].get("title", "")
            )
            if legacy_title == payload["title"] and items[0].get("content_source_url") == payload["content_source_url"]:
                self.client.request(
                    "draft/update",
                    payload={"media_id": state["draft_media_id"], "index": 0, "articles": uploaded_payload},
                )
                draft = self.client.request("draft/get", payload={"media_id": state["draft_media_id"]})
                items = draft.get("news_item", [])
        if (
            len(items) != 1
            or items[0].get("title") != payload["title"]
            or (items[0].get("content_source_url") or "") != (payload.get("content_source_url") or "")
        ):
            raise ValueError("微信草稿与选定发布稿不一致，未提交发布")
        expected_text = "".join(BeautifulSoup(uploaded_payload["content"], "html.parser").get_text().split())
        received_text = "".join(BeautifulSoup(items[0].get("content", ""), "html.parser").get_text().split())
        if expected_text != received_text:
            raise ValueError("微信草稿正文与选定稿件不一致，未提交发布")
        if emphasized_investment_notice(uploaded_payload["content"]) and not emphasized_investment_notice(
            items[0].get("content", "")
        ):
            raise ValueError("微信草稿中的投资声明未保留加粗红色样式，未提交发布")
        if manifest.get("fingerprint_version") == 2 and not draft_matches(items[0], uploaded_payload, images=True):
            raise ValueError("微信草稿图片与选定稿件不一致，未提交发布")
        if manifest.get("assets") and len(
            BeautifulSoup(items[0].get("content", ""), "html.parser").find_all("img")
        ) < len(manifest["assets"]):
            raise ValueError("微信草稿缺少应有的原创配图，未提交发布")
        if state.get("revision_pending"):
            save("draft_created", revision_pending=False)
        if draft_only:
            save("draft_created", last_error=None)
            return state
        save("submit_started", last_error=None)
        try:
            submitted = self.client.request("freepublish/submit", payload={"media_id": state["draft_media_id"]})
            if not submitted.get("publish_id"):
                raise WeChatUncertain("发布接口未返回 publish_id，请先核对公众号后台")
        except WeChatUncertain:
            save("submit_uncertain")
            raise
        except WeChatError as exc:
            save("draft_created", last_error=str(exc))
            raise
        save("publishing", publish_id=submitted["publish_id"])
        return self.poll(state, journal, wait_seconds)

    def poll(self, state, journal, wait_seconds=30):
        deadline = time.monotonic() + max(0, wait_seconds)
        while True:
            response = self.client.request("freepublish/get", payload={"publish_id": state["publish_id"]})
            code = response.get("publish_status")
            state["wechat_publish_status"] = code
            if code == 0:
                items = response.get("article_detail", {}).get("item_list", [])
                state.update(
                    status="published",
                    wechat_article_id=response.get("article_id"),
                    urls=[item["article_url"] for item in items if item.get("article_url")],
                )
                private_json(journal, state)
                self.mark_published(state["article_id"], state.get("kind", "news"))
                return state
            if code not in {1, 2, 3, 4, 5, 6}:
                state["status"] = "publish_result_unknown"
                private_json(journal, state)
                raise WeChatUncertain("微信尚未返回可识别的发布状态，请稍后查询，未重复提交")
            if code != 1:
                state.update(status="publish_failed", fail_idx=response.get("fail_idx", []))
                private_json(journal, state)
                return state
            state["status"] = "publishing"
            private_json(journal, state)
            if time.monotonic() >= deadline:
                return state
            time.sleep(min(2, max(0, deadline - time.monotonic())))

    def mark_published(self, article_id, kind="news"):
        with Session(self.engine) as session, session.begin():
            article = session.get(EditorialArticle if kind == "editorial" else NewsArticle, article_id)
            if article is not None and article.published_to_wechat_at is None:
                article.published_to_wechat_at = utcnow()
                article.review_status = "approved"

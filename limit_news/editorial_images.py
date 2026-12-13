"""Download photos from the selected reports, retaining provenance and original files."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from urllib.parse import urlsplit

from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from .feeds import ArticleCandidate, enrich_article, unique_images
from .http import HttpClient
from .media import download_image
from .models import NewsArticle


def photo_signature(picture):
    small = picture.convert("L").resize((9, 8))
    return sum((small.getpixel((x, y)) > small.getpixel((x + 1, y))) << (y * 8 + x) for y in range(8) for x in range(8))


def export_photo(original, destination):
    """Keep originals intact; make a compatible copy without cropping or removing marks."""
    with Image.open(original) as picture:
        if picture.width < 360 or picture.height < 200:
            raise ValueError("图片分辨率过低，不用于正文")
        signature = photo_signature(picture)
        if picture.format == "JPEG" and original.stat().st_size <= 1024 * 1024:
            destination.write_bytes(original.read_bytes())
        else:
            copy = ImageOps.exif_transpose(picture).convert("RGB")
            copy.thumbnail((2000, 2000))
            copy.save(destination, "JPEG", quality=88, optimize=True)
            if destination.stat().st_size > 1024 * 1024:
                copy.thumbnail((1400, 1400))
                copy.save(destination, "JPEG", quality=80, optimize=True)
        if destination.stat().st_size > 1024 * 1024:
            raise ValueError("图片超过公众号上传大小限制")
        return signature


def collect_source_photos(settings, engine, directory, sources, *, count=3, minimum=2):
    directory.mkdir(parents=True, exist_ok=True)
    client = HttpClient(settings)
    candidates = []
    try:
        with Session(engine) as session:
            for source in sources:
                row = session.get(NewsArticle, source["article_id"])
                cached = []
                if row:
                    cached = [
                        {
                            "url": img.url,
                            "caption": img.caption or "",
                            "credit": img.credit or "",
                            "local_path": img.local_path,
                        }
                        for img in row.images
                    ]
                candidate = ArticleCandidate(
                    source["url"],
                    source["title"],
                    "",
                    "",
                    "en",
                    "rss_summary",
                    None,
                    "",
                )
                enrich_article(
                    candidate, {"fetch_fulltext": True, "article_hosts": [urlsplit(source["url"]).hostname]}, client
                )
                # Fresh article-body photos first; cached assets are a fallback for unavailable pages.
                choices = unique_images(candidate.images + source.get("images", []) + cached)
                paths = {item["url"]: item.get("local_path") for item in cached}
                for item in choices:
                    item.setdefault("local_path", paths.get(item["url"]))
                candidates.append((source, choices[:8]))
        assets, signatures, used_urls, errors = [], [], set(), []
        # Round robin across reports so a gallery from one publisher does not monopolize the article.
        for position in range(max((len(items) for _, items in candidates), default=0)):
            for source, items in candidates:
                if position >= len(items) or len(assets) >= count:
                    continue
                item = items[position]
                if item["url"] in used_urls:
                    continue
                used_urls.add(item["url"])
                try:
                    photo = SimpleNamespace(url=item["url"], local_path=item.get("local_path"))
                    original = (settings.data_dir / photo.local_path).resolve() if photo.local_path else None
                    if (
                        original is None
                        or not original.is_relative_to(settings.data_dir.resolve())
                        or not original.is_file()
                    ):
                        download_image(photo, settings, client)
                        original = (settings.data_dir / photo.local_path).resolve()
                    output = directory / f"photo-{len(assets) + 1}.jpg"
                    signature = export_photo(original, output)
                    if any(bin(signature ^ previous).count("1") <= 4 for previous in signatures):
                        output.unlink()
                        continue
                    signatures.append(signature)
                    credit = item.get("credit", "").strip()
                    assets.append(
                        {
                            "file": "assets/" + output.name,
                            "caption": "图片：" + credit if credit else "",
                            "original_caption": item.get("caption", ""),
                            "credit": credit,
                            "role": "source_photo",
                            "origin": "source_article",
                            "rights": "source_unverified",
                            "source_id": source["source_id"],
                            "source_article_id": source["article_id"],
                            "source_page": source["url"],
                            "publisher": source["publisher"],
                            "source_url": item["url"],
                            "original_file": str(original.relative_to(settings.data_dir.resolve())),
                            "original_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
                            "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                        }
                    )
                except Exception as exc:
                    errors.append(f"{source['source_id']}: {type(exc).__name__}: {str(exc)[:120]}")
        if len(assets) < minimum:
            raise ValueError(
                f"原报道中仅取得 {len(assets)} 张可用照片，至少需要 {minimum} 张；未用自制图替代。"
                + "；".join(errors[-4:])
            )
        return assets
    finally:
        client.close()

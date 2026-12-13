from __future__ import annotations

import json
import os
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def boolean(name: str, default: bool) -> bool:
    value = os.getenv(name, str(default)).lower()
    if value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError(f"{name} 必须是 true 或 false")
    return value in {"true", "1", "yes"}


def path_setting(name: str, default: str) -> Path:
    path = Path(os.getenv(name, default)).expanduser()
    return path if path.is_absolute() else ROOT / path


@dataclass(frozen=True)
class Settings:
    database_url: str
    timezone: str
    poll_interval_minutes: int
    max_age_hours: int
    max_items_per_source: int
    request_timeout: float
    request_retries: int
    request_delay: float
    user_agent: str
    proxy: str
    sources_file: Path
    watchlist_file: Path
    data_dir: Path
    export_dir: Path
    download_images: bool
    max_images: int
    max_image_bytes: int
    translation_provider: str
    translation_api_base: str
    translation_api_key: str
    translation_model: str
    translation_timeout: float
    translation_batch_size: int
    translation_max_attempts: int
    google_translate_url: str
    mymemory_translate_url: str
    log_level: str
    editorial_enabled: bool = False
    editorial_upload_drafts: bool = False
    editorial_api_base: str = "https://api.openai.com/v1"
    editorial_api_key: str = dataclass_field(default="", repr=False)
    editorial_model: str = "gpt-4o-mini"
    editorial_hours: int = 48
    editorial_min_chars: int = 1200
    editorial_max_chars: int = 2600

    @classmethod
    def load(cls) -> Settings:
        load_dotenv(ROOT / ".env")
        settings = cls(
            database_url=os.getenv("DATABASE_URL", "mysql+pymysql://root@127.0.0.1:3306/limit_news?charset=utf8mb4"),
            timezone=os.getenv("TIMEZONE", "Asia/Shanghai"),
            poll_interval_minutes=int(os.getenv("POLL_INTERVAL_MINUTES", "10")),
            max_age_hours=int(os.getenv("MAX_AGE_HOURS", "48")),
            max_items_per_source=int(os.getenv("MAX_ITEMS_PER_SOURCE", "30")),
            request_timeout=float(os.getenv("REQUEST_TIMEOUT", "20")),
            request_retries=int(os.getenv("REQUEST_RETRIES", "2")),
            request_delay=float(os.getenv("REQUEST_DELAY_SECONDS", "1")),
            user_agent=os.getenv("USER_AGENT", "LimitNews/1.0 (personal news research; RSS reader)"),
            proxy=os.getenv("HTTP_PROXY_URL", ""),
            sources_file=path_setting("SOURCES_FILE", "config/sources.json"),
            watchlist_file=path_setting("WATCHLIST_FILE", "config/watchlist.json"),
            data_dir=path_setting("DATA_DIR", "data"),
            export_dir=path_setting("EXPORT_DIR", "exports"),
            download_images=boolean("DOWNLOAD_IMAGES", True),
            max_images=int(os.getenv("MAX_IMAGES_PER_ARTICLE", "3")),
            max_image_bytes=int(float(os.getenv("MAX_IMAGE_MB", "8")) * 1024 * 1024),
            translation_provider=os.getenv("TRANSLATION_PROVIDER", "mymemory").lower(),
            translation_api_base=os.getenv("TRANSLATION_API_BASE", "https://api.openai.com/v1").rstrip("/"),
            translation_api_key=os.getenv("TRANSLATION_API_KEY", ""),
            translation_model=os.getenv("TRANSLATION_MODEL", "gpt-4o-mini"),
            translation_timeout=float(os.getenv("TRANSLATION_TIMEOUT", "60")),
            translation_batch_size=int(os.getenv("TRANSLATION_BATCH_SIZE", "20")),
            translation_max_attempts=int(os.getenv("TRANSLATION_MAX_ATTEMPTS", "5")),
            google_translate_url=os.getenv(
                "GOOGLE_TRANSLATE_URL", "https://translate.googleapis.com/translate_a/single"
            ),
            mymemory_translate_url=os.getenv("MYMEMORY_TRANSLATE_URL", "https://api.mymemory.translated.net/get"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            editorial_enabled=boolean("EDITORIAL_ENABLED", False),
            editorial_upload_drafts=boolean("EDITORIAL_UPLOAD_DRAFTS", False),
            editorial_api_base=os.getenv(
                "EDITOR_API_BASE", os.getenv("TRANSLATION_API_BASE", "https://api.openai.com/v1")
            ).rstrip("/"),
            editorial_api_key=os.getenv("EDITOR_API_KEY", os.getenv("TRANSLATION_API_KEY", "")),
            editorial_model=os.getenv("EDITOR_MODEL", "gpt-4o-mini"),
            editorial_hours=int(os.getenv("EDITORIAL_HOURS", "48")),
            editorial_min_chars=int(os.getenv("EDITORIAL_MIN_CHARS", "1200")),
            editorial_max_chars=int(os.getenv("EDITORIAL_MAX_CHARS", "2600")),
        )
        ZoneInfo(settings.timezone)
        for field in [
            "poll_interval_minutes",
            "max_age_hours",
            "max_items_per_source",
            "request_timeout",
            "max_images",
            "max_image_bytes",
            "translation_timeout",
            "translation_batch_size",
            "translation_max_attempts",
        ]:
            if getattr(settings, field) <= 0:
                raise ValueError(f"{field} 必须大于 0")
        if settings.request_retries < 0 or settings.request_delay < 0:
            raise ValueError("重试次数及请求间隔不能为负数")
        if settings.translation_provider not in {"mymemory", "google", "openai", "none"}:
            raise ValueError("TRANSLATION_PROVIDER 只支持 mymemory/google/openai/none")
        if (
            settings.editorial_hours <= 0
            or settings.editorial_min_chars <= 0
            or settings.editorial_max_chars < settings.editorial_min_chars
        ):
            raise ValueError("原创文章的时效和长度设置无效")
        return settings

    def sources(self) -> list[dict]:
        sources = json.loads(self.sources_file.read_text(encoding="utf-8"))
        keys = set()
        for source in sources:
            if source["key"] in keys:
                raise ValueError(f"重复的新闻源 key: {source['key']}")
            keys.add(source["key"])
            for field in ["name", "feed_url", "homepage", "language", "category"]:
                if not source.get(field):
                    raise ValueError(f"{source['key']} 缺少 {field}")
        return sources

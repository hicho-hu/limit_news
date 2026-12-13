#!/usr/bin/env python3
"""Read-only validation of a limit_news article, evidence bundle and optional media package."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


def project_directory(explicit=None):
    candidates = (
        [explicit]
        if explicit
        else [
            Path.cwd(),
            os.getenv("LIMIT_NEWS_PROJECT"),
            "/Users/huichao/PycharmProjects/limit_news",
        ]
    )
    for value in candidates:
        if value:
            path = Path(value).expanduser().resolve()
            if (path / "main.py").is_file() and (path / "limit_news" / "editorial.py").is_file():
                return path
    raise ValueError("未找到 limit_news 项目，请通过 --project 指定项目根目录")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def matches(text, alias):
    if alias.isascii():
        return re.search(r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])", text.lower()) is not None
    return alias in text


def validate(project, bundle_path, report_path, manifest_path=None, *, historical=False):
    sys.path.insert(0, str(project))
    from limit_news.config import Settings
    from limit_news.editorial import (
        closing_paragraphs,
        content_blocks,
        render_content,
        report_paragraphs,
        validate_report,
    )
    from limit_news.wechat import emphasized_investment_notice, publication_fingerprint

    settings = Settings.load()
    bundle, report = load_json(bundle_path), load_json(report_path)
    sources = bundle.get("sources", [])
    if not 3 <= len(sources) <= 4 or len({source["publisher"] for source in sources}) != len(sources):
        raise ValueError("需要3–4家独立媒体；实际独立性和转载关系仍需阅读材料确认")
    if len({source["source_id"] for source in sources}) != len(sources):
        raise ValueError("来源编号重复")
    encoded = json.dumps(
        [{k: v for k, v in item.items() if k != "translation"} for item in sources], ensure_ascii=False, sort_keys=True
    )
    if hashlib.sha256(encoded.encode()).hexdigest() != bundle.get("fingerprint"):
        raise ValueError("证据包指纹不一致")
    current = datetime.now(timezone.utc)
    stale = []
    for source in sources:
        date = datetime.fromisoformat(source["published_at_utc"].replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError("来源发布时间必须包含时区")
        if date > current + timedelta(minutes=10):
            raise ValueError("来源发布时间晚于当前时间")
        if date < current - timedelta(hours=settings.editorial_hours):
            stale.append(source["source_id"])
    if stale and not historical:
        raise ValueError(
            "来源超出当前时效窗口：" + ", ".join(stale) + "；历史稿修订可显式用 --historical，不能冒称新资讯"
        )
    characters = validate_report(settings, bundle, report)
    focus_text = report["title"] + "\n" + report["lead"]["text"]
    coverage = load_json(Path(__file__).resolve().parents[1] / "references" / "coverage.json")
    focus = []
    for lane in ("core_people", "related_people"):
        for profile in coverage[lane]:
            if any(matches(focus_text, alias) for alias in profile["aliases"] + profile["companies"]):
                focus.append({"name": profile["name"], "priority": "core" if lane == "core_people" else "related"})
    if not focus:
        raise ValueError("标题或导语未落入科技大佬/关键人物及相关公司的选题范围；若用户已改范围，按新要求另行处理")
    ending_chars = sum(len(item["text"]) for _, item in closing_paragraphs(report))
    result = {
        "status": "passed",
        "focus": focus,
        "characters": characters,
        "body_characters": sum(len(item["text"]) for item in report_paragraphs(report, include_closing=False)),
        "closing_characters": ending_chars,
        "historical_sources": stale,
        "sources": [
            {"id": source["source_id"], "publisher": source["publisher"], "evidence_kind": source["evidence_kind"]}
            for source in sources
        ],
    }
    if manifest_path:
        manifest = load_json(manifest_path)
        if manifest.get("kind") != "editorial" or manifest.get("fingerprint_version") != 2:
            raise ValueError("需要当前原创图文发布包（版本2）")
        if publication_fingerprint(manifest) != manifest["fingerprint"]:
            raise ValueError("发布包指纹不一致")
        assets = manifest.get("assets", [])
        if len(assets) < 2:
            raise ValueError("至少需要两张原报道图片")
        by_id = {source["source_id"]: source for source in sources}
        for asset in assets:
            source = by_id.get(asset.get("source_id"), {})
            if (
                asset.get("origin") != "source_article"
                or asset.get("role") != "source_photo"
                or source.get("url") != asset.get("source_page")
                or source.get("article_id") != asset.get("source_article_id")
            ):
                raise ValueError("图片缺少匹配本次报道的出处记录")
            path = (manifest_path.parent / asset["file"]).resolve()
            if (
                not path.is_relative_to(manifest_path.parent)
                or not path.is_file()
                or checksum(path) != asset.get("sha256")
            ):
                raise ValueError("上传副本路径或哈希无效")
            raw = (settings.data_dir / asset.get("original_file", "")).resolve()
            if (
                not raw.is_relative_to(settings.data_dir.resolve())
                or not raw.is_file()
                or checksum(raw) != asset.get("original_sha256")
            ):
                raise ValueError("本地原图路径或哈希无效")
            if asset.get("credit") and asset["credit"] not in asset.get("caption", ""):
                raise ValueError("图片署名未保留在公开图注中")
        payload = manifest["payload"]
        content = payload["content"]
        if payload["title"] != report["title"] or content != render_content(report, sources, assets):
            raise ValueError("发布包与本次稿件正文或排版不一致")
        if payload.get("content_source_url") or re.search(r"\[S\d|报道来源与核对说明|查看报道原文", content):
            raise ValueError("公众号正文仍含来源清单、编号或阅读原文链接")
        if not emphasized_investment_notice(content):
            raise ValueError("缺少红色加粗的投资声明")
        blocks = content_blocks(report, assets)
        positions = [i for i, block in enumerate(blocks) if block["type"] == "image"]
        if (
            len(positions) != len(assets)
            or not positions[0]
            or any(
                not any(block["type"] == "paragraph" for block in blocks[a + 1 : b])
                for a, b in zip(positions, positions[1:])
            )
        ):
            raise ValueError("图片未正确穿插正文段落")
        result.update(images=len(assets), investment_notice_red_bold=True, manifest=str(manifest_path))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--historical", action="store_true", help="仅检查既有历史稿，不将材料时效视为新资讯")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        project = project_directory(args.project)
        bundle, report = args.bundle.resolve(), args.report.resolve()
        manifest = args.manifest.resolve() if args.manifest else None
        python = project / ".venv" / "bin" / "python"
        if not args.worker and python.is_file() and Path(sys.prefix).resolve() != (project / ".venv").resolve():
            command = [
                str(python),
                str(Path(__file__).resolve()),
                "--worker",
                "--project",
                str(project),
                "--bundle",
                str(bundle),
                "--report",
                str(report),
            ]
            if manifest:
                command.extend(["--manifest", str(manifest)])
            if args.historical:
                command.append("--historical")
            return subprocess.run(command, cwd=project, check=False).returncode
        print(
            json.dumps(
                validate(project, bundle, report, manifest, historical=args.historical), ensure_ascii=False, indent=2
            )
        )
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {"status": "failed", "error_type": type(exc).__name__, "message": str(exc)[:400]}, ensure_ascii=False
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

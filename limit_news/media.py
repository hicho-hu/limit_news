from __future__ import annotations

import hashlib
import io
import warnings

from PIL import Image


def download_image(image, settings, client) -> None:
    if not client.allowed(image.url):
        raise ValueError("图片站 robots 未允许下载；保留原图 URL")
    response = client.get(image.url, max_bytes=settings.max_image_bytes, respect_robots=True)
    body = response.content
    # 按真实文件格式校验，不把 HTML 验证页面误存为图片。
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(body)) as picture:
            picture.verify()
            image_format = picture.format
    extensions = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
    if image_format not in extensions:
        raise ValueError("不支持的图片类型")
    checksum = hashlib.sha256(body).hexdigest()
    relative = "images/" + checksum[:2] + "/" + checksum + extensions[image_format]
    path = settings.data_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(body)
    temporary.replace(path)
    image.local_path = relative
    image.checksum = checksum
    image.mime_type = Image.MIME.get(image_format, response.headers.get("Content-Type", "image/jpeg"))
    image.download_status = "downloaded"
    image.download_error = None

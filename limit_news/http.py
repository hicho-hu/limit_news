from __future__ import annotations

import ipaddress
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def public_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password:
        raise ValueError("无效的公开 HTTP URL")
    if host.lower() == "localhost" or host.lower().endswith((".local", ".localhost")):
        raise ValueError("不采集本机地址")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise ValueError("不采集内网地址")
    return url


class HttpClient:
    def __init__(self, settings):
        self.settings = settings
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": settings.user_agent})
        if settings.proxy:
            self.session.proxies.update({"http": settings.proxy, "https": settings.proxy})
        retry = Retry(
            total=settings.request_retries,
            backoff_factor=0.7,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["GET"],
            respect_retry_after_header=False,
        )
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.last_request = {}
        self.robots = {}

    def get(self, url, *, headers=None, max_bytes=5 * 1024 * 1024, timeout=None, respect_robots=False):
        public_url(url)
        # 手动处理重定向，避免重定向到本地地址，也让 robots 能约束目标页。
        for _ in range(6):
            if respect_robots and not self.allowed(url):
                raise ValueError("robots 未允许访问目标地址")
            host = urlsplit(url).netloc
            delay = self.settings.request_delay - (time.monotonic() - self.last_request.get(host, 0))
            if delay > 0:
                time.sleep(delay)
            self.last_request[host] = time.monotonic()
            with self.session.get(
                url,
                headers=headers,
                timeout=timeout or self.settings.request_timeout,
                stream=True,
                allow_redirects=False,
            ) as response:
                if response.is_redirect:
                    from urllib.parse import urljoin

                    url = public_url(urljoin(url, response.headers["Location"]))
                    continue
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise ValueError("响应体超过大小限制")
                response._content = bytes(body)
                response._content_consumed = True
                return response
        raise ValueError("重定向次数过多")

    def allowed(self, url: str) -> bool:
        parts = urlsplit(public_url(url))
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self.robots.get(origin)
        if cached is None or time.monotonic() - cached[1] > 3600:
            parser = RobotFileParser()
            try:
                response = self.get(origin + "/robots.txt", max_bytes=512 * 1024)
                parser.parse(response.text.splitlines())
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    parser.parse([])
                    parser.allow_all = True
                else:
                    parser.disallow_all = True
            except (requests.RequestException, ValueError):
                parser.disallow_all = True
            self.robots[origin] = (parser, time.monotonic())
        return self.robots[origin][0].can_fetch(self.settings.user_agent, url)

    def close(self):
        self.session.close()

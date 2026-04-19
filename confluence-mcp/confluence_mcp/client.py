"""
Confluence REST API Client
支持 Confluence Server / Data Center，使用 PAT 认证。
请求头伪装浏览器以绕过可能的内网请求拦截。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse, unquote

import httpx


# 伪装浏览器的请求头
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


@dataclass
class PageInfo:
    """Confluence 页面信息"""

    page_id: str
    title: str
    space_key: str
    version: int
    body_html: str
    url: str
    last_modified: str | None = None
    last_modifier: str | None = None


class ConfluenceClient:
    """Confluence Server/Data Center REST API 客户端"""

    def __init__(self, base_url: str, pat: str, verify_ssl: bool = True):
        self.base_url = base_url.rstrip("/")
        self.pat = pat
        self.verify_ssl = verify_ssl
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                headers={
                    **BROWSER_HEADERS,
                    "Authorization": f"Bearer {self.pat}",
                },
                verify=self.verify_ssl,
                timeout=httpx.Timeout(30.0, connect=10.0),
                follow_redirects=True,
            )
        return self._client

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    # ------------------------------------------------------------------ #
    #  URL 解析：从 Confluence 链接中提取 pageId 或 spaceKey+title
    # ------------------------------------------------------------------ #

    def parse_confluence_url(self, url: str) -> dict:
        """
        解析 Confluence URL，支持多种格式：
        - /pages/viewpage.action?pageId=12345
        - /display/SPACE/Page+Title
        - /spaces/SPACE/pages/12345/Page+Title  (新版 URL)
        - /wiki/spaces/SPACE/pages/12345/...     (带 /wiki 前缀)
        """
        parsed = urlparse(url)
        path = parsed.path
        query = parsed.query

        # 格式 1: ?pageId=xxx
        page_id_match = re.search(r"pageId=(\d+)", query or "")
        if page_id_match:
            return {"page_id": page_id_match.group(1)}

        # 格式 2: /display/SPACE/Title
        display_match = re.search(r"/display/([^/]+)/(.+?)(?:\?|$)", path)
        if display_match:
            space_key = display_match.group(1)
            title = unquote(display_match.group(2).replace("+", " "))
            return {"space_key": space_key, "title": title}

        # 格式 3: /spaces/SPACE/pages/ID/... 或 /wiki/spaces/SPACE/pages/ID/...
        spaces_match = re.search(r"/spaces/([^/]+)/pages/(\d+)", path)
        if spaces_match:
            return {
                "space_key": spaces_match.group(1),
                "page_id": spaces_match.group(2),
            }

        raise ValueError(
            f"无法解析 Confluence URL: {url}\n"
            "支持的格式:\n"
            "  - .../pages/viewpage.action?pageId=12345\n"
            "  - .../display/SPACE/Page+Title\n"
            "  - .../spaces/SPACE/pages/12345/..."
        )

    # ------------------------------------------------------------------ #
    #  API 调用
    # ------------------------------------------------------------------ #

    async def get_page_by_id(self, page_id: str) -> PageInfo:
        """通过 pageId 获取页面"""
        client = await self._get_client()
        api_url = (
            f"{self.base_url}/rest/api/content/{page_id}"
            f"?expand=body.storage,version,space,history.lastUpdated"
        )
        resp = await client.get(api_url)
        resp.raise_for_status()
        return self._parse_page_response(resp.json())

    async def get_page_by_title(self, space_key: str, title: str) -> PageInfo:
        """通过 spaceKey + title 获取页面"""
        client = await self._get_client()
        api_url = (
            f"{self.base_url}/rest/api/content"
            f"?spaceKey={space_key}&title={title}"
            f"&expand=body.storage,version,space,history.lastUpdated"
        )
        resp = await client.get(api_url)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        if not results:
            raise ValueError(f"未找到页面: space={space_key}, title={title}")
        return self._parse_page_response(results[0])

    async def get_page_from_url(self, url: str) -> PageInfo:
        """从 Confluence URL 获取页面内容"""
        parsed = self.parse_confluence_url(url)
        if "page_id" in parsed:
            return await self.get_page_by_id(parsed["page_id"])
        else:
            return await self.get_page_by_title(parsed["space_key"], parsed["title"])

    async def get_child_pages(self, page_id: str) -> list[dict]:
        """获取子页面列表"""
        client = await self._get_client()
        api_url = (
            f"{self.base_url}/rest/api/content/{page_id}/child/page"
            f"?expand=version"
            f"&limit=50"
        )
        resp = await client.get(api_url)
        resp.raise_for_status()
        data = resp.json()
        return [
            {
                "page_id": r["id"],
                "title": r["title"],
                "url": f"{self.base_url}{r.get('_links', {}).get('webui', '')}",
            }
            for r in data.get("results", [])
        ]

    async def get_page_attachments(self, page_id: str) -> list[dict]:
        """获取页面附件列表"""
        client = await self._get_client()
        api_url = (
            f"{self.base_url}/rest/api/content/{page_id}/child/attachment"
            f"?limit=50"
        )
        resp = await client.get(api_url)
        resp.raise_for_status()
        data = resp.json()
        return [
            {
                "title": r["title"],
                "media_type": r.get("metadata", {}).get("mediaType", ""),
                "size": r.get("extensions", {}).get("fileSize", 0),
                "download_url": f"{self.base_url}{r.get('_links', {}).get('download', '')}",
            }
            for r in data.get("results", [])
        ]

    # ------------------------------------------------------------------ #
    #  Image download
    # ------------------------------------------------------------------ #

    async def download_attachment(self, page_id: str, filename: str) -> tuple[bytes, str]:
        """
        Download an attachment file from a Confluence page.

        Returns:
            (file_bytes, media_type)
        """
        client = await self._get_client()
        api_url = (
            f"{self.base_url}/rest/api/content/{page_id}"
            f"/child/attachment?filename={filename}&expand=version"
        )
        resp = await client.get(api_url)
        resp.raise_for_status()
        data = resp.json()
        results = data.get("results", [])
        if not results:
            raise ValueError(f"Attachment not found: {filename}")

        att = results[0]
        download_path = att.get("_links", {}).get("download", "")
        media_type = att.get("metadata", {}).get("mediaType", "image/png")

        if not download_path:
            raise ValueError(f"No download link for attachment: {filename}")

        download_url = f"{self.base_url}{download_path}"
        resp = await client.get(download_url)
        resp.raise_for_status()
        return resp.content, media_type

    async def download_image_url(self, url: str) -> tuple[bytes, str]:
        """
        Download an image from a URL.

        Returns:
            (image_bytes, media_type)
        """
        client = await self._get_client()
        resp = await client.get(url)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "image/png")
        # Extract base mime type (remove charset etc.)
        media_type = content_type.split(";")[0].strip()
        return resp.content, media_type

    # ------------------------------------------------------------------ #
    #  辅助方法
    # ------------------------------------------------------------------ #

    def _parse_page_response(self, data: dict) -> PageInfo:
        """从 API 响应解析出 PageInfo"""
        history = data.get("history", {})
        last_updated = history.get("lastUpdated", {})
        return PageInfo(
            page_id=data["id"],
            title=data["title"],
            space_key=data.get("space", {}).get("key", ""),
            version=data.get("version", {}).get("number", 0),
            body_html=data.get("body", {}).get("storage", {}).get("value", ""),
            url=f"{self.base_url}{data.get('_links', {}).get('webui', '')}",
            last_modified=last_updated.get("when"),
            last_modifier=last_updated.get("by", {}).get("displayName"),
        )

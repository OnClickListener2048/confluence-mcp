"""
Confluence MCP Server
提供以下 Tools:
  - get_confluence_page: 获取并解析 Confluence 页面内容
  - get_page_structure: 获取页面内容摘要（结构信息）
  - search_in_page: 在页面中搜索相关内容（轻量级 RAG）
  - get_child_pages: 获取子页面列表
  - get_page_attachments: 获取页面附件列表
"""

from __future__ import annotations

import os
import sys
import logging

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from confluence_mcp.client import ConfluenceClient
from confluence_mcp.converter import confluence_html_to_markdown, extract_content_summary, extract_image_refs
from confluence_mcp.chunker import chunk_markdown
from confluence_mcp.retriever import search_with_context

# ------------------------------------------------------------------ #
#  配置
# ------------------------------------------------------------------ #

# 加载 .env 文件（从当前工作目录或项目根目录）
load_dotenv()

logger = logging.getLogger("confluence-mcp")

CONFLUENCE_BASE_URL = os.getenv("CONFLUENCE_BASE_URL", "")
CONFLUENCE_PAT = os.getenv("CONFLUENCE_PAT", "")
CONFLUENCE_VERIFY_SSL = os.getenv("CONFLUENCE_VERIFY_SSL", "true").lower() in ("true", "1", "yes")

# ------------------------------------------------------------------ #
#  MCP Server
# ------------------------------------------------------------------ #

mcp = FastMCP(
    "Confluence Reader",
    instructions="读取和分析 Confluence 文档内容，支持文字、表格、代码块等",
)


def _get_client() -> ConfluenceClient:
    """获取 Confluence 客户端实例"""
    if not CONFLUENCE_BASE_URL:
        raise ValueError(
            "未配置 CONFLUENCE_BASE_URL。\n"
            "请在 .env 文件或环境变量中设置:\n"
            "  CONFLUENCE_BASE_URL=https://confluence.yourcompany.com\n"
            "  CONFLUENCE_PAT=your_token"
        )
    if not CONFLUENCE_PAT:
        raise ValueError(
            "未配置 CONFLUENCE_PAT。\n"
            "请在 .env 文件或环境变量中设置 Personal Access Token。"
        )
    return ConfluenceClient(
        base_url=CONFLUENCE_BASE_URL,
        pat=CONFLUENCE_PAT,
        verify_ssl=CONFLUENCE_VERIFY_SSL,
    )


# ------------------------------------------------------------------ #
#  Tool: get_confluence_page
# ------------------------------------------------------------------ #

@mcp.tool()
async def get_confluence_page(url: str) -> str:
    """
    获取 Confluence 页面的完整内容，转换为 Markdown 格式。

    支持的 URL 格式:
    - https://confluence.example.com/pages/viewpage.action?pageId=12345
    - https://confluence.example.com/display/SPACE/Page+Title
    - https://confluence.example.com/spaces/SPACE/pages/12345/Page+Title

    返回的 Markdown 保留了文档结构（标题、表格、代码块、列表等）。
    拿到内容后，你可以根据内容回答用户的问题，如果内容中找不到答案就回复不知道。

    Args:
        url: Confluence 页面的完整 URL
    """
    client = _get_client()
    try:
        page = await client.get_page_from_url(url)

        # 转换为 Markdown
        markdown_content = confluence_html_to_markdown(
            page.body_html, base_url=CONFLUENCE_BASE_URL
        )

        # 构造返回内容
        header = (
            f"# {page.title}\n\n"
            f"- **Space**: {page.space_key}\n"
            f"- **Page ID**: {page.page_id}\n"
            f"- **Version**: {page.version}\n"
        )
        if page.last_modified:
            header += f"- **最后修改**: {page.last_modified}"
            if page.last_modifier:
                header += f" (by {page.last_modifier})"
            header += "\n"
        header += f"- **URL**: {page.url}\n"

        return f"{header}\n---\n\n{markdown_content}"

    finally:
        await client.close()


# ------------------------------------------------------------------ #
#  Tool: get_page_structure
# ------------------------------------------------------------------ #

@mcp.tool()
async def get_page_structure(url: str) -> str:
    """
    获取 Confluence 页面的结构概览，包括目录大纲、是否包含表格/代码/图片等信息。
    适合在获取完整内容前，先了解页面结构。

    Args:
        url: Confluence 页面的完整 URL
    """
    client = _get_client()
    try:
        page = await client.get_page_from_url(url)
        summary = extract_content_summary(page.body_html)

        lines = [
            f"# 页面结构: {page.title}",
            f"- Space: {page.space_key}",
            f"- 预估字数: ~{summary['word_count']} 词",
            f"- 包含表格: {'是' if summary['has_tables'] else '否'}",
            f"- 包含代码块: {'是' if summary['has_code_blocks'] else '否'}",
            f"- 包含图片: {'是' if summary['has_images'] else '否'}",
            "",
            "## 目录大纲",
        ]
        if summary["headings"]:
            lines.extend(summary["headings"])
        else:
            lines.append("(无标题结构)")

        return "\n".join(lines)

    finally:
        await client.close()


# ------------------------------------------------------------------ #
#  Tool: search_in_page (轻量级 RAG)
# ------------------------------------------------------------------ #

@mcp.tool()
async def search_in_page(url: str, question: str, top_k: int = 5) -> str:
    """
    在 Confluence 页面中搜索与问题相关的内容片段。

    使用 BM25 关键词检索（不依赖 embedding 模型），将文档切分为段落/表格/代码块，
    然后找出与问题最相关的片段返回。适合在长文档中精准定位信息。

    对于较短的文档（<5000字），建议直接使用 get_confluence_page 获取全文。
    对于较长的文档，使用此工具可以更精准地找到相关内容。

    Args:
        url: Confluence 页面的完整 URL
        question: 用户的问题或搜索关键词
        top_k: 返回最相关的片段数量，默认5个
    """
    client = _get_client()
    try:
        page = await client.get_page_from_url(url)

        # 转换为 Markdown
        markdown_content = confluence_html_to_markdown(
            page.body_html, base_url=CONFLUENCE_BASE_URL
        )

        # 切分文档
        chunks = chunk_markdown(markdown_content)

        if not chunks:
            return f"页面 \"{page.title}\" 内容为空，无法搜索。"

        # 如果文档较短，直接返回全文
        total_chars = sum(len(c.content) for c in chunks)
        if total_chars < 5000:
            return (
                f"# {page.title}\n\n"
                f"文档较短（{total_chars}字），以下是全文内容：\n\n"
                f"---\n\n{markdown_content}"
            )

        # BM25 检索
        relevant_chunks = search_with_context(
            chunks, question, top_k=top_k, context_window=1
        )

        if not relevant_chunks:
            return (
                f"在页面 \"{page.title}\" 中未找到与 \"{question}\" 相关的内容。\n"
                f"文档共 {len(chunks)} 个片段，{total_chars} 字。\n"
                f"建议尝试不同的关键词，或使用 get_confluence_page 获取全文。"
            )

        # 构造结果
        lines = [
            f"# 在 \"{page.title}\" 中搜索: {question}",
            f"找到 {len(relevant_chunks)} 个相关片段（文档共 {len(chunks)} 个片段）",
            "",
        ]

        for i, chunk in enumerate(relevant_chunks, 1):
            lines.append(f"---")
            lines.append(f"### 片段 {i} [{chunk.chunk_type}]")
            if chunk.context_header:
                lines.append(f"📍 位置: {chunk.context_header}")
            lines.append("")
            lines.append(chunk.content)
            lines.append("")

        lines.append("---")
        lines.append("")
        lines.append(
            "如果以上片段不包含所需信息，可以尝试使用 get_confluence_page 获取完整文档内容。"
        )

        return "\n".join(lines)

    finally:
        await client.close()


# ------------------------------------------------------------------ #
#  Tool: get_page_images (vision)
# ------------------------------------------------------------------ #

@mcp.tool()
async def get_page_images(url: str, max_images: int = 10) -> list:
    """
    Download images from a Confluence page and return them for visual analysis.

    The LLM can directly see and describe the image content (diagrams,
    screenshots, architecture charts, etc.).

    Use this when:
    - The user asks about diagrams or screenshots in the page
    - You need to understand visual content (flowcharts, architecture, UI)
    - The text content alone is insufficient to answer the question

    Each image is returned along with its filename, alt text, and the heading
    section it belongs to, so you can correlate images with document structure.

    Args:
        url: Full Confluence page URL
        max_images: Maximum number of images to download (default 10)
    """
    from mcp.server.fastmcp.utilities.types import Image

    client = _get_client()
    try:
        page = await client.get_page_from_url(url)
        image_refs = extract_image_refs(page.body_html, base_url=CONFLUENCE_BASE_URL)

        if not image_refs:
            return f'Page "{page.title}" contains no images.'

        results = []
        errors = []

        # Summary header
        results.append(
            f'# Images in "{page.title}"\n'
            f'Found {len(image_refs)} image(s). '
            f'Downloading up to {max_images}.\n'
        )

        for i, ref in enumerate(image_refs[:max_images]):
            try:
                if ref.is_attachment:
                    img_bytes, media_type = await client.download_attachment(
                        page.page_id, ref.src
                    )
                else:
                    img_bytes, media_type = await client.download_image_url(ref.src)

                # Determine image format from media type
                fmt = media_type.split("/")[-1]  # e.g. "image/png" -> "png"
                if fmt == "jpeg":
                    fmt = "jpg"

                # Add context text before the image
                context_parts = [f"### Image {i + 1}: {ref.alt or ref.src}"]
                if ref.context:
                    context_parts.append(f"Section: {ref.context}")
                context_parts.append(f"Source: {ref.src}")
                results.append("\n".join(context_parts))

                # Add the actual image for LLM vision
                results.append(Image(data=img_bytes, format=fmt))

            except Exception as e:
                errors.append(f"- Image {i + 1} ({ref.src}): {e}")

        if errors:
            results.append(
                "\n## Failed to download:\n" + "\n".join(errors)
            )

        return results

    finally:
        await client.close()


# ------------------------------------------------------------------ #
#  Tool: get_child_pages
# ------------------------------------------------------------------ #

@mcp.tool()
async def get_child_pages(url: str) -> str:
    """
    获取 Confluence 页面的子页面列表。
    适合浏览文档树结构，找到需要的子页面。

    Args:
        url: Confluence 父页面的完整 URL
    """
    client = _get_client()
    try:
        page = await client.get_page_from_url(url)
        children = await client.get_child_pages(page.page_id)

        if not children:
            return f"页面 \"{page.title}\" 没有子页面。"

        lines = [f"# \"{page.title}\" 的子页面 ({len(children)} 个)\n"]
        for i, child in enumerate(children, 1):
            lines.append(f"{i}. **{child['title']}** (ID: {child['page_id']})")
            if child["url"]:
                lines.append(f"   URL: {child['url']}")

        return "\n".join(lines)

    finally:
        await client.close()


# ------------------------------------------------------------------ #
#  Tool: get_page_attachments
# ------------------------------------------------------------------ #

@mcp.tool()
async def get_page_attachments(url: str) -> str:
    """
    获取 Confluence 页面的附件列表（图片、文档等）。

    Args:
        url: Confluence 页面的完整 URL
    """
    client = _get_client()
    try:
        page = await client.get_page_from_url(url)
        attachments = await client.get_page_attachments(page.page_id)

        if not attachments:
            return f"页面 \"{page.title}\" 没有附件。"

        lines = [f"# \"{page.title}\" 的附件 ({len(attachments)} 个)\n"]
        for i, att in enumerate(attachments, 1):
            size_kb = att["size"] / 1024 if att["size"] else 0
            lines.append(
                f"{i}. **{att['title']}** ({att['media_type']}, {size_kb:.1f} KB)"
            )

        return "\n".join(lines)

    finally:
        await client.close()


# ------------------------------------------------------------------ #
#  入口
# ------------------------------------------------------------------ #

def main():
    """启动 MCP Server (stdio 模式)"""
    # 配置日志
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        stream=sys.stderr,  # MCP 协议使用 stdout，日志输出到 stderr
    )

    if not CONFLUENCE_BASE_URL or not CONFLUENCE_PAT:
        logger.warning(
            "CONFLUENCE_BASE_URL 或 CONFLUENCE_PAT 未设置。"
            "请在 .env 文件中配置。Server 将启动但调用 tool 时会报错。"
        )

    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

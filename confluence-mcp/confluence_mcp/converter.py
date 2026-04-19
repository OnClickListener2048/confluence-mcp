"""
Confluence HTML → Markdown 转换器
针对 Confluence storage format（XHTML）做了特殊处理：
- 表格保留为 Markdown table
- 代码块 (ac:structured-macro) 转为 fenced code block
- 图片提取 alt 和 src
- 状态宏、信息面板等转为可读文本
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from bs4 import BeautifulSoup, Tag, NavigableString
from markdownify import MarkdownConverter, ATX


class ConfluenceMarkdownConverter(MarkdownConverter):
    """扩展 markdownify，处理 Confluence 特有的 HTML 标签"""

    def __init__(self, base_url: str = "", **kwargs):
        self.confluence_base_url = base_url
        super().__init__(
            heading_style=ATX,
            bullets="-",
            strip=["script", "style"],
            **kwargs,
        )

    def convert_ac_structured_macro(self, el: Tag, text: str, convert_as_inline: bool) -> str:  # noqa: ARG002
        """处理 Confluence 宏"""
        macro_name = el.get("ac:name", "")

        # 代码块宏
        if macro_name == "code":
            language = ""
            body = ""
            for child in el.children:
                if isinstance(child, Tag):
                    if child.name == "ac:parameter" and child.get("ac:name") == "language":
                        language = child.get_text(strip=True)
                    elif child.name == "ac:plain-text-body":
                        body = child.get_text()
            return f"\n```{language}\n{body.strip()}\n```\n"

        # 信息/提示/警告面板
        if macro_name in ("info", "note", "warning", "tip"):
            icon = {"info": "ℹ️", "note": "📝", "warning": "⚠️", "tip": "💡"}.get(
                macro_name, ""
            )
            title = ""
            body_text = text.strip()
            for child in el.children:
                if isinstance(child, Tag) and child.name == "ac:parameter" and child.get("ac:name") == "title":
                    title = child.get_text(strip=True)
            header = f"{icon} **{title}**" if title else f"{icon} **{macro_name.upper()}**"
            return f"\n> {header}\n> {body_text}\n\n"

        # 展开宏 (Expand)
        if macro_name == "expand":
            title = "展开内容"
            for child in el.children:
                if isinstance(child, Tag) and child.name == "ac:parameter" and child.get("ac:name") == "title":
                    title = child.get_text(strip=True)
            return f"\n<details><summary>{title}</summary>\n\n{text.strip()}\n\n</details>\n"

        # TOC 宏 - 忽略
        if macro_name == "toc":
            return ""

        # 其他宏 - 保留文本内容
        if text.strip():
            return f"\n[宏: {macro_name}]\n{text.strip()}\n"
        return ""

    def convert_ac_image(self, el: Tag, text: str, convert_as_inline: bool) -> str:  # noqa: ARG002
        """处理 Confluence 图片标签"""
        alt = ""
        src = ""

        for child in el.children:
            if isinstance(child, Tag):
                if child.name == "ri:attachment":
                    filename = child.get("ri:filename", "")
                    alt = filename
                    src = f"[附件: {filename}]"
                elif child.name == "ri:url":
                    src = child.get("ri:value", "")
                    alt = src

        if not alt:
            alt = el.get("ac:alt", "image")

        return f"![{alt}]({src})"

    def convert_ac_link(self, el: Tag, text: str, convert_as_inline: bool) -> str:  # noqa: ARG002
        """处理 Confluence 内部链接"""
        # 提取链接文字
        link_body = ""
        page_title = ""

        for child in el.children:
            if isinstance(child, Tag):
                if child.name == "ri:page":
                    page_title = child.get("ri:content-title", "")
                elif child.name == "ac:link-body" or child.name == "ac:plain-text-link-body":
                    link_body = child.get_text(strip=True)

        display = link_body or page_title or text.strip() or "链接"
        return f"[{display}]"

    def convert_ri_attachment(self, el: Tag, text: str, convert_as_inline: bool) -> str:  # noqa: ARG002
        """处理附件引用"""
        filename = el.get("ri:filename", "")
        return f"[附件: {filename}]" if filename else ""

    def convert_ac_task_list(self, el: Tag, text: str, convert_as_inline: bool) -> str:  # noqa: ARG002
        """处理任务列表"""
        return f"\n{text}\n"

    def convert_ac_task(self, el: Tag, text: str, convert_as_inline: bool) -> str:  # noqa: ARG002
        """处理单个任务"""
        # 检查是否已完成
        status = el.find("ac:task-status")
        checked = status and status.get_text(strip=True) == "complete" if status else False
        body = el.find("ac:task-body")
        body_text = body.get_text(strip=True) if body else text.strip()
        checkbox = "[x]" if checked else "[ ]"
        return f"- {checkbox} {body_text}\n"


def _preprocess_confluence_html(html: str) -> str:
    """预处理 Confluence storage format HTML"""
    # Confluence 使用 ac: 和 ri: 命名空间前缀
    # BeautifulSoup 处理这些需要替换为合法的标签名
    html = re.sub(r"<(/?)(ac|ri):", r"<\1\2-", html)
    html = re.sub(r'(ac|ri):', r'\1-', html)
    return html


def confluence_html_to_markdown(html: str, base_url: str = "") -> str:
    """
    将 Confluence storage format HTML 转换为 Markdown

    Args:
        html: Confluence 页面的 body.storage HTML
        base_url: Confluence 基础 URL，用于补全相对链接

    Returns:
        Markdown 格式的文本
    """
    if not html or not html.strip():
        return "(空页面)"

    # 预处理
    processed_html = _preprocess_confluence_html(html)

    # 使用自定义转换器
    converter = ConfluenceMarkdownConverter(base_url=base_url)
    markdown = converter.convert(processed_html)

    # 后处理：清理多余空行
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    markdown = markdown.strip()

    return markdown


def extract_content_summary(html: str) -> dict:
    """
    从 Confluence HTML 中提取内容结构摘要

    Returns:
        {
            "has_tables": bool,
            "has_code_blocks": bool,
            "has_images": bool,
            "headings": list[str],
            "word_count": int,
        }
    """
    processed_html = _preprocess_confluence_html(html)
    soup = BeautifulSoup(processed_html, "html.parser")

    headings = []
    for tag in soup.find_all(re.compile(r"^h[1-6]$")):
        level = int(tag.name[1])
        headings.append(f"{'#' * level} {tag.get_text(strip=True)}")

    text = soup.get_text(separator=" ", strip=True)

    return {
        "has_tables": bool(soup.find("table")),
        "has_code_blocks": bool(
            soup.find("ac-structured-macro", attrs={"ac-name": "code"})
            or soup.find("code")
            or soup.find("pre")
        ),
        "has_images": bool(
            soup.find("ac-image") or soup.find("img")
        ),
        "headings": headings,
        "word_count": len(text.split()),
    }


@dataclass
class ImageRef:
    """A reference to an image found in a Confluence page."""

    src: str                 # URL or attachment filename
    alt: str                 # alt text
    is_attachment: bool      # True = Confluence attachment, False = external URL
    context: str = ""       # surrounding heading / text for context


def extract_image_refs(html: str, base_url: str = "") -> list[ImageRef]:
    """
    Extract all image references from Confluence storage-format HTML.

    Returns a list of ImageRef with their URLs (resolved to absolute)
    and contextual information.
    """
    if not html or not html.strip():
        return []

    processed = _preprocess_confluence_html(html)
    soup = BeautifulSoup(processed, "html.parser")
    images: list[ImageRef] = []

    def _find_heading_context(el: Tag) -> str:
        """Walk up the DOM to find the nearest heading."""
        node = el
        while node:
            prev = node.find_previous(re.compile(r"^h[1-6]$"))
            if prev:
                return prev.get_text(strip=True)
            node = node.parent
        return ""

    # 1. Confluence <ac-image> tags
    for ac_img in soup.find_all("ac-image"):
        alt = ac_img.get("ac-alt", "")
        ctx = _find_heading_context(ac_img)

        # attachment image
        ri_att = ac_img.find("ri-attachment")
        if ri_att:
            filename = ri_att.get("ri-filename", "")
            images.append(ImageRef(
                src=filename,
                alt=alt or filename,
                is_attachment=True,
                context=ctx,
            ))
            continue

        # external URL image
        ri_url = ac_img.find("ri-url")
        if ri_url:
            url = ri_url.get("ri-value", "")
            images.append(ImageRef(
                src=url,
                alt=alt or url,
                is_attachment=False,
                context=ctx,
            ))
            continue

    # 2. Standard <img> tags
    for img in soup.find_all("img"):
        src = img.get("src", "")
        if not src:
            continue
        alt = img.get("alt", "")
        ctx = _find_heading_context(img)

        # Resolve relative URLs
        is_att = False
        if src.startswith("/"):
            src = f"{base_url}{src}"
            is_att = True  # likely an attachment served by Confluence
        elif not src.startswith(("http://", "https://")):
            src = f"{base_url}/{src}"
            is_att = True

        images.append(ImageRef(
            src=src,
            alt=alt,
            is_attachment=is_att,
            context=ctx,
        ))

    return images

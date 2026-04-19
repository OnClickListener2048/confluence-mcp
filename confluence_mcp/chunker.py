"""
Markdown 文档智能切分器
根据文档结构（标题、表格、代码块、段落）将 Markdown 切分为语义完整的 chunks。
每个 chunk 保留其所属的标题层级上下文。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Chunk:
    """一个文档片段"""

    content: str
    heading_path: list[str] = field(default_factory=list)
    chunk_type: str = "paragraph"  # paragraph, table, code, list
    index: int = 0

    @property
    def context_header(self) -> str:
        """返回带层级上下文的标题路径，如 '# 部署指南 > ## 前置条件'"""
        return " > ".join(self.heading_path) if self.heading_path else ""

    @property
    def full_text(self) -> str:
        """返回带上下文的完整文本（用于检索和展示）"""
        parts = []
        if self.heading_path:
            parts.append(f"[{self.context_header}]")
        parts.append(self.content.strip())
        return "\n".join(parts)

    def __len__(self) -> int:
        return len(self.content)


def chunk_markdown(
    markdown: str,
    max_chunk_size: int = 1000,
    min_chunk_size: int = 50,
    overlap_lines: int = 1,
) -> list[Chunk]:
    """
    将 Markdown 文本按结构切分为 chunks。

    策略:
    1. 按标题（# ## ###）分割为 section
    2. 每个 section 内，表格和代码块作为独立 chunk
    3. 普通段落如果过长，按句子边界再切分
    4. 过短的段落合并到相邻 chunk

    Args:
        markdown: Markdown 文本
        max_chunk_size: 单个 chunk 最大字符数
        min_chunk_size: 低于此长度的段落尝试合并
        overlap_lines: chunk 间重叠的行数（提供上下文衔接）

    Returns:
        Chunk 列表
    """
    if not markdown or not markdown.strip():
        return []

    lines = markdown.split("\n")
    sections = _split_by_headings(lines)
    chunks: list[Chunk] = []
    chunk_index = 0

    for heading_path, section_lines in sections:
        section_chunks = _process_section(
            section_lines, heading_path, max_chunk_size, min_chunk_size
        )
        for chunk in section_chunks:
            chunk.index = chunk_index
            chunk_index += 1
            chunks.append(chunk)

    # 过滤空 chunk
    chunks = [c for c in chunks if c.content.strip()]

    # 添加重叠上下文
    if overlap_lines > 0:
        chunks = _add_overlap(chunks, overlap_lines)

    return chunks


def _split_by_headings(lines: list[str]) -> list[tuple[list[str], list[str]]]:
    """
    按 Markdown 标题将文档分割为 sections。
    返回 [(heading_path, section_lines), ...]

    heading_path 保留标题层级，例如：
      # A → ["# A"]
      ## B (在 # A 下) → ["# A", "## B"]
    """
    sections: list[tuple[list[str], list[str]]] = []
    current_headings: list[tuple[int, str]] = []  # [(level, heading_text), ...]
    current_lines: list[str] = []
    heading_re = re.compile(r"^(#{1,6})\s+(.+)$")

    for line in lines:
        match = heading_re.match(line)
        if match:
            # 保存之前的 section
            if current_lines:
                path = [h for _, h in current_headings]
                sections.append((path[:], current_lines))
                current_lines = []

            level = len(match.group(1))
            heading_text = match.group(0)  # 保留 # 前缀

            # 更新标题栈：移除同级或更低级的标题
            while current_headings and current_headings[-1][0] >= level:
                current_headings.pop()
            current_headings.append((level, heading_text))
        else:
            current_lines.append(line)

    # 最后一个 section
    if current_lines:
        path = [h for _, h in current_headings]
        sections.append((path[:], current_lines))

    return sections


def _process_section(
    lines: list[str],
    heading_path: list[str],
    max_chunk_size: int,
    min_chunk_size: int,
) -> list[Chunk]:
    """处理单个 section，识别表格、代码块并切分段落"""
    chunks: list[Chunk] = []
    buffer: list[str] = []

    i = 0
    while i < len(lines):
        line = lines[i]

        # 检测代码块 (```)
        if line.strip().startswith("```"):
            # 先 flush buffer
            if buffer:
                chunks.extend(
                    _split_paragraph(
                        "\n".join(buffer), heading_path, max_chunk_size, min_chunk_size
                    )
                )
                buffer = []

            code_lines = [line]
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < len(lines):
                code_lines.append(lines[i])
                i += 1

            chunks.append(
                Chunk(
                    content="\n".join(code_lines),
                    heading_path=heading_path[:],
                    chunk_type="code",
                )
            )
            continue

        # 检测表格 (| xxx | xxx |)
        if re.match(r"^\s*\|", line):
            # 先 flush buffer
            if buffer:
                chunks.extend(
                    _split_paragraph(
                        "\n".join(buffer), heading_path, max_chunk_size, min_chunk_size
                    )
                )
                buffer = []

            table_lines = [line]
            i += 1
            while i < len(lines) and re.match(r"^\s*\|", lines[i]):
                table_lines.append(lines[i])
                i += 1

            chunks.append(
                Chunk(
                    content="\n".join(table_lines),
                    heading_path=heading_path[:],
                    chunk_type="table",
                )
            )
            continue

        buffer.append(line)
        i += 1

    # Flush 剩余 buffer
    if buffer:
        chunks.extend(
            _split_paragraph(
                "\n".join(buffer), heading_path, max_chunk_size, min_chunk_size
            )
        )

    return chunks


def _split_paragraph(
    text: str,
    heading_path: list[str],
    max_chunk_size: int,
    min_chunk_size: int,
) -> list[Chunk]:
    """将段落文本按大小切分"""
    text = text.strip()
    if not text:
        return []

    # 不需要切分
    if len(text) <= max_chunk_size:
        return [
            Chunk(content=text, heading_path=heading_path[:], chunk_type="paragraph")
        ]

    # 按双换行（段落边界）切分
    paragraphs = re.split(r"\n\s*\n", text)

    chunks: list[Chunk] = []
    current_buffer = ""

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        if len(current_buffer) + len(para) + 2 <= max_chunk_size:
            current_buffer = f"{current_buffer}\n\n{para}" if current_buffer else para
        else:
            if current_buffer:
                chunks.append(
                    Chunk(
                        content=current_buffer,
                        heading_path=heading_path[:],
                        chunk_type="paragraph",
                    )
                )
            # 如果单个段落就超过 max_chunk_size，按句子切分
            if len(para) > max_chunk_size:
                chunks.extend(
                    _split_by_sentences(para, heading_path, max_chunk_size)
                )
                current_buffer = ""
            else:
                current_buffer = para

    if current_buffer:
        chunks.append(
            Chunk(
                content=current_buffer,
                heading_path=heading_path[:],
                chunk_type="paragraph",
            )
        )

    # 合并过短的 chunks
    if len(chunks) > 1:
        chunks = _merge_small_chunks(chunks, min_chunk_size, max_chunk_size)

    return chunks


def _split_by_sentences(
    text: str, heading_path: list[str], max_chunk_size: int
) -> list[Chunk]:
    """按句子边界切分超长段落"""
    # 中英文句子结束符
    sentences = re.split(r"(?<=[。！？.!?\n])\s*", text)
    chunks: list[Chunk] = []
    current = ""

    for sent in sentences:
        if len(current) + len(sent) + 1 <= max_chunk_size:
            current = f"{current} {sent}" if current else sent
        else:
            if current:
                chunks.append(
                    Chunk(
                        content=current.strip(),
                        heading_path=heading_path[:],
                        chunk_type="paragraph",
                    )
                )
            current = sent

    if current:
        chunks.append(
            Chunk(
                content=current.strip(),
                heading_path=heading_path[:],
                chunk_type="paragraph",
            )
        )

    return chunks


def _merge_small_chunks(
    chunks: list[Chunk], min_size: int, max_size: int
) -> list[Chunk]:
    """合并过短的相邻 chunks"""
    if not chunks:
        return chunks

    merged: list[Chunk] = [chunks[0]]
    for chunk in chunks[1:]:
        last = merged[-1]
        if (
            len(last.content) < min_size
            and len(last.content) + len(chunk.content) + 2 <= max_size
            and last.chunk_type == chunk.chunk_type
        ):
            merged[-1] = Chunk(
                content=f"{last.content}\n\n{chunk.content}",
                heading_path=last.heading_path,
                chunk_type=last.chunk_type,
            )
        else:
            merged.append(chunk)

    return merged


def _add_overlap(chunks: list[Chunk], overlap_lines: int) -> list[Chunk]:
    """给 chunk 添加前后重叠行，提供上下文衔接"""
    for i in range(1, len(chunks)):
        prev_lines = chunks[i - 1].content.strip().split("\n")
        overlap = "\n".join(prev_lines[-overlap_lines:])
        if overlap.strip():
            chunks[i].content = f"(...) {overlap}\n{chunks[i].content}"
    return chunks

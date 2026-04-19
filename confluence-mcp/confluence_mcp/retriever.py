"""
轻量级 BM25 检索器
纯 Python 实现，不依赖任何外部模型或向量数据库。
英文文档检索，支持 stemming 提升召回率。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from confluence_mcp.chunker import Chunk

# ------------------------------------------------------------------ #
#  简易 Porter Stemmer（提升英文检索召回率）
# ------------------------------------------------------------------ #

def _stem(word: str) -> str:
    """简化版 stemming：去除常见英文后缀，提升检索召回"""
    if len(word) <= 3:
        return word
    # 按优先级依次尝试去后缀
    suffixes = [
        ("ational", "ate"), ("tional", "tion"), ("encies", "ence"),
        ("ances", "ance"), ("ments", "ment"), ("iness", "y"),
        ("ously", "ous"), ("ively", "ive"), ("fully", "ful"),
        ("ation", "ate"), ("ness", ""), ("ment", ""), ("ible", ""),
        ("able", ""), ("ings", ""), ("tion", "t"), ("sion", "s"),
        ("ally", "al"), ("ence", ""), ("ance", ""),
        ("ing", ""), ("ies", "y"), ("ous", ""), ("ive", ""),
        ("ful", ""), ("ers", ""), ("est", ""), ("ess", ""),
        ("ed", ""), ("ly", ""), ("er", ""), ("es", ""), ("s", ""),
    ]
    for suffix, replacement in suffixes:
        if word.endswith(suffix) and len(word) - len(suffix) + len(replacement) >= 3:
            return word[: -len(suffix)] + replacement
    return word


# ------------------------------------------------------------------ #
#  分词器
# ------------------------------------------------------------------ #

def tokenize(text: str) -> list[str]:
    """
    英文分词：正则提取 token + stemming + 停用词过滤。
    支持 camelCase 和 snake_case 拆分。
    """
    text = text.lower()

    # 提取英文单词和数字（保留 . 用于版本号等）
    raw_tokens = re.findall(r"[a-z0-9]+(?:[._][a-z0-9]+)*", text)

    tokens: list[str] = []
    for token in raw_tokens:
        # 拆分 snake_case: some_variable -> [some, variable]
        parts = token.split("_")
        for part in parts:
            # 拆分 camelCase: someVariable -> [some, variable]
            sub_parts = re.findall(r"[a-z]+|[0-9]+", part)
            for sp in sub_parts:
                if sp and sp not in _STOPWORDS:
                    tokens.append(_stem(sp))
        # 也保留完整 token（用于精确匹配，如 "api_key"）
        if "_" in token or "." in token:
            if token not in _STOPWORDS:
                tokens.append(token)

    return tokens


# 英文停用词
_STOPWORDS = frozenset(
    {
        "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "do", "does", "did", "will", "would", "shall",
        "should", "may", "might", "must", "can", "could", "of", "in", "to",
        "for", "with", "on", "at", "from", "by", "as", "or", "and", "but",
        "if", "not", "no", "so", "it", "its", "this", "that", "these", "those",
        "then", "than", "too", "very", "just", "about", "above", "after",
        "again", "all", "also", "am", "any", "because", "before", "between",
        "both", "each", "few", "further", "get", "got", "he", "her", "here",
        "him", "his", "how", "i", "into", "me", "more", "most", "my", "nor",
        "now", "only", "other", "our", "out", "own", "re", "same", "she",
        "some", "such", "there", "they", "them", "their", "through", "under",
        "until", "up", "us", "we", "what", "when", "where", "which", "while",
        "who", "whom", "why", "you", "your",
    }
)


# ------------------------------------------------------------------ #
#  BM25 检索器
# ------------------------------------------------------------------ #

@dataclass
class BM25Index:
    """BM25 索引"""

    chunks: list[Chunk] = field(default_factory=list)
    tokenized_docs: list[list[str]] = field(default_factory=list)
    doc_freqs: dict[str, int] = field(default_factory=dict)  # token -> 出现在多少文档中
    doc_lengths: list[int] = field(default_factory=list)
    avg_doc_length: float = 0.0
    n_docs: int = 0

    # BM25 参数
    k1: float = 1.5  # term frequency saturation
    b: float = 0.75  # length normalization


def build_index(chunks: list[Chunk]) -> BM25Index:
    """
    构建 BM25 索引

    Args:
        chunks: 文档片段列表

    Returns:
        BM25Index 索引对象
    """
    index = BM25Index(chunks=chunks)
    index.n_docs = len(chunks)

    if not chunks:
        return index

    # 对每个 chunk 分词
    for chunk in chunks:
        tokens = tokenize(chunk.full_text)
        index.tokenized_docs.append(tokens)
        index.doc_lengths.append(len(tokens))

    index.avg_doc_length = (
        sum(index.doc_lengths) / len(index.doc_lengths)
        if index.doc_lengths
        else 0
    )

    # 计算 document frequency
    for tokens in index.tokenized_docs:
        unique_tokens = set(tokens)
        for token in unique_tokens:
            index.doc_freqs[token] = index.doc_freqs.get(token, 0) + 1

    return index


def search(
    index: BM25Index,
    query: str,
    top_k: int = 5,
    min_score: float = 0.1,
) -> list[tuple[Chunk, float]]:
    """
    BM25 检索

    Args:
        index: BM25 索引
        query: 查询文本
        top_k: 返回前 K 个结果
        min_score: 最低分数阈值

    Returns:
        [(chunk, score), ...] 按相关性降序排列
    """
    if not index.chunks:
        return []

    query_tokens = tokenize(query)
    if not query_tokens:
        return []

    scores = []
    for doc_idx in range(index.n_docs):
        score = _compute_bm25_score(index, query_tokens, doc_idx)
        if score > min_score:
            scores.append((index.chunks[doc_idx], score))

    # 按分数降序排列
    scores.sort(key=lambda x: x[1], reverse=True)

    return scores[:top_k]


def _compute_bm25_score(
    index: BM25Index, query_tokens: list[str], doc_idx: int
) -> float:
    """计算单个文档的 BM25 分数"""
    doc_tokens = index.tokenized_docs[doc_idx]
    doc_len = index.doc_lengths[doc_idx]
    tf_map = Counter(doc_tokens)

    score = 0.0
    for q_token in query_tokens:
        if q_token not in index.doc_freqs:
            continue

        tf = tf_map.get(q_token, 0)
        if tf == 0:
            continue

        df = index.doc_freqs[q_token]

        # IDF: log((N - df + 0.5) / (df + 0.5) + 1)
        idf = math.log((index.n_docs - df + 0.5) / (df + 0.5) + 1.0)

        # TF normalization
        tf_norm = (tf * (index.k1 + 1)) / (
            tf + index.k1 * (1 - index.b + index.b * doc_len / index.avg_doc_length)
        )

        score += idf * tf_norm

    return score


# ------------------------------------------------------------------ #
#  高级检索：组合关键词匹配 + BM25
# ------------------------------------------------------------------ #

def search_with_context(
    chunks: list[Chunk],
    query: str,
    top_k: int = 5,
    context_window: int = 1,
) -> list[Chunk]:
    """
    检索相关 chunks 并包含上下文窗口。

    除了返回匹配的 chunk，还会附带其前后相邻的 chunk，
    确保 LLM 能看到完整的上下文。

    Args:
        chunks: 所有文档 chunks
        query: 用户查询
        top_k: 返回前 K 个匹配
        context_window: 每个匹配前后附带的 chunk 数量

    Returns:
        去重、排序后的相关 chunk 列表
    """
    index = build_index(chunks)
    results = search(index, query, top_k=top_k)

    if not results:
        return []

    # 收集结果 chunk 及其上下文的索引
    selected_indices: set[int] = set()
    for chunk, _score in results:
        idx = chunk.index
        for offset in range(-context_window, context_window + 1):
            neighbor_idx = idx + offset
            if 0 <= neighbor_idx < len(chunks):
                selected_indices.add(neighbor_idx)

    # 按原始顺序返回
    return [chunks[i] for i in sorted(selected_indices)]

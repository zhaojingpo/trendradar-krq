# coding=utf-8
"""
聚合源标题的原始媒体名提取

Google News 等聚合型 RSS 的条目标题固定为「正文标题 - 媒体名」，
推送时把结尾的媒体名提取为来源标签，标题本身只保留正文，
可以避免所有条目都显示成同一个聚合器名称。

Bing News 的标题不带媒体名后缀，媒体名在独立的 ``news_source`` 字段里，
因此单独处理。

仅对聚合型 feed 生效，普通 RSS 源标题不受影响。
"""

import re
from typing import Dict, Optional, Tuple

# 已知聚合型 feed 的域名特征（命中才做媒体名提取）
AGGREGATOR_HOSTS = ("news.google.com",)

# Bing News 搜索 RSS 的域名特征（媒体名在 news_source 字段）
BING_HOSTS = ("bing.com/news/search",)

# 媒体名长度上限，超过则判定为标题正文的一部分
MAX_MEDIA_LENGTH = 30

# 媒体名里出现这些标点说明不是媒体名，而是标题正文
_SENTENCE_PUNCT = re.compile(r"[，。！？；：、,!?;:]")


def is_aggregator_feed(feed_url: str) -> bool:
    """判断是否为标题带媒体名后缀的聚合型 feed（需要提取原始媒体名）"""
    if not feed_url:
        return False
    url = feed_url.lower()
    return any(host in url for host in AGGREGATOR_HOSTS)


def is_bing_news_feed(feed_url: str) -> bool:
    """判断是否为 Bing News 搜索 RSS（媒体名在 news_source 字段）"""
    if not feed_url:
        return False
    url = feed_url.lower()
    return any(host in url for host in BING_HOSTS)


def split_media_suffix(title: str, feed_url: str = "") -> Tuple[str, Optional[str]]:
    """从聚合源标题中分离原始媒体名

    Args:
        title: 原始标题
        feed_url: 该条目的 feed 地址（用于判断是否为聚合源）

    Returns:
        (清理后的标题, 媒体名)；非聚合源或无法识别时返回 (原标题, None)
    """
    if not title or not is_aggregator_feed(feed_url):
        return title, None

    text = title.strip()
    if " - " not in text:
        return title, None

    head, media = text.rsplit(" - ", 1)
    head, media = head.strip(), media.strip()

    if not head or not media:
        return title, None
    if len(media) > MAX_MEDIA_LENGTH:
        return title, None
    if _SENTENCE_PUNCT.search(media):
        return title, None

    return head, media


def resolve_media_name(
    title: str, feed_url: str = "", news_source: str = ""
) -> Tuple[str, Optional[str]]:
    """统一解析展示标题与原始媒体名

    - Google News：从标题尾部拆出媒体名，标题只留正文
    - Bing News：标题原样使用，媒体名取 news_source 字段
    - 普通 RSS：标题原样使用，无媒体名

    Args:
        title: 原始标题
        feed_url: 该条目的 feed 地址
        news_source: 解析器提取到的媒体名字段（Bing 的 news_source）

    Returns:
        (展示标题, 媒体名或 None)
    """
    if is_bing_news_feed(feed_url):
        media = (news_source or "").strip()
        if media and len(media) <= MAX_MEDIA_LENGTH:
            return title, media
        return title, None

    return split_media_suffix(title, feed_url)


def resolve_display(item: Dict) -> Tuple[str, str]:
    """从条目字典解析展示用标题与来源名

    优先使用上游已计算好的 display_title / media_name，
    缺失时回退到原始 title 与 feed 名称。
    """
    title = item.get("display_title") or item.get("title", "")
    source = (
        item.get("media_name")
        or item.get("feed_name")
        or item.get("feed_id")
        or "RSS"
    )
    return title, source

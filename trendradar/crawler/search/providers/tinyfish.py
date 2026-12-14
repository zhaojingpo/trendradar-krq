# coding=utf-8
"""
TinyFish 联网搜索引擎插件

文档：https://docs.tinyfish.ai
- 端点：GET {api_base}/?query=<关键词>
- 鉴权：请求头 X-API-Key: <API_KEY>
- 免费额度：12,000 次/天（30 次/分、500 次/时），免绑卡
- 特点：网页索引为主，中英文都能出结果，返回 site_name / snippet / date

与博查、Tavily 的关键差异（实测 2026-12-14）：
- 只支持 GET + query 参数。count / recency / date 等参数会被静默忽略，
  单页固定返回 10 条，翻页用 page（从 0 开始）。
- 支持英文双引号短语与 site: 操作符，可用 site: 限定招聘站等来源。
- 不返回相关性评分，score 统一填 0，避免 min_score 门槛误杀。
- 时间过滤没有原生参数，调用方的 freshness_days 交给本地
  is_within_days 兜底；返回的 date 字段时有时无，缺失属正常。
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from trendradar.crawler.search.providers.common import HttpSearchProvider, to_iso
from trendradar.storage.base import SearchItem


class TinyFishSearchProvider(HttpSearchProvider):
    """TinyFish 搜索引擎插件"""

    name: str = "tinyfish"
    max_query_length: int = 400
    key_hint: str = (
        "请在 config.yaml 的 web_search.providers.tinyfish.api_key "
        "或环境变量 TINYFISH_API_KEY 中填写"
    )

    # 单页固定返回条数（服务端硬编码，count 参数无效）
    PAGE_SIZE: int = 10

    def _auth_headers(self) -> Dict[str, str]:
        return {"X-API-Key": self.api_key}

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        base = (self.api_base or "https://api.search.tinyfish.ai").rstrip("/")

        params: Dict[str, Any] = {"query": query}

        # 需要超过一页时按页号取（page 从 0 开始）
        page = self.provider_config.get("page")
        if page not in (None, "", 0, "0"):
            try:
                params["page"] = max(0, int(page))
            except (TypeError, ValueError):
                pass
        elif count > self.PAGE_SIZE:
            # 调用方要的条数一页给不够，取第 2 页凑数
            params["page"] = 1

        # 免费版没有时间范围参数，时效交给本地漏斗过滤；
        # exclude_sites 也没有原生参数，同样交给本地漏斗兜底。
        return "GET", base, {}, params

    def _parse_response(self, data: Dict[str, Any], query: str) -> List[SearchItem]:
        raw_results = data.get("results") or []
        if not isinstance(raw_results, list):
            return []

        items: List[SearchItem] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue

            url = str(entry.get("url") or "").strip()
            title = str(entry.get("title") or "").strip()
            if not title and not url:
                continue
            if not title:
                title = url

            snippet = str(entry.get("snippet") or "").strip()

            items.append(
                SearchItem(
                    title=title,
                    topic_id="",
                    url=url,
                    query=query,
                    provider=self.name,
                    snippet=snippet,
                    summary=snippet,
                    content="",
                    site_name=str(entry.get("site_name") or "").strip(),
                    published_at=to_iso(entry.get("date")),
                    # 无相关性评分，保持 0 让本地漏斗跳过质量分门槛
                    score=0.0,
                    raw_score=0.0,
                    authority=-1,
                )
            )

        return items

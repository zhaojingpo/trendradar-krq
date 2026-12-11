# coding=utf-8
"""
Tavily 联网搜索引擎插件

文档：https://docs.tavily.com/documentation/api-reference/endpoint/search
- 端点：POST {api_base}/search
- 鉴权：Authorization: Bearer <API_KEY>
- 免费额度：每月 1,000 积分（注册免绑卡）
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from trendradar.crawler.search.providers.common import (
    HttpSearchProvider,
    normalize_domains,
    to_iso,
)
from trendradar.storage.base import SearchItem


class TavilySearchProvider(HttpSearchProvider):
    """Tavily 搜索引擎插件"""

    name: str = "tavily"
    max_query_length: int = 400
    key_hint: str = (
        "请在 config.yaml 的 web_search.providers.tavily.api_key "
        "或环境变量 TAVILY_API_KEY 中填写"
    )

    def _auth_headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        base = self.api_base or "https://api.tavily.com"
        body: Dict[str, Any] = {
            "query": query,
            "max_results": min(20, count),
            "search_depth": str(self.provider_config.get("search_depth", "basic") or "basic"),
            "topic": str(self.provider_config.get("topic", "general") or "general"),
            "include_published_date": True,
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }

        # Tavily 用 start_date 做发布时间下限（YYYY-MM-DD）
        cutoff = self._cutoff_date(freshness_days, reference_date)
        if cutoff is not None:
            body["start_date"] = cutoff.strftime("%Y-%m-%d")

        # 排除域名交给引擎原生参数；剩余的由本地漏斗兜底
        domains = normalize_domains(exclude_sites)
        if domains:
            body["exclude_domains"] = domains

        return "POST", f"{base}/search", body, None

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

            try:
                raw_score = float(entry.get("score") or 0.0)
            except (TypeError, ValueError):
                raw_score = 0.0
            # Tavily 的 score 本身就是 0~1，直接沿用
            score = round(min(1.0, max(0.0, raw_score)), 4)

            content = str(entry.get("raw_content") or "").strip()
            snippet = str(entry.get("content") or "").strip()

            items.append(
                SearchItem(
                    title=title,
                    topic_id="",
                    url=url,
                    query=query,
                    provider=self.name,
                    snippet=snippet,
                    summary=snippet,
                    content=content,
                    site_name="",
                    published_at=to_iso(entry.get("published_date")),
                    score=score,
                    raw_score=raw_score,
                    authority=-1,
                )
            )

        return items

# coding=utf-8
"""
Exa 联网搜索引擎插件

文档：https://docs.exa.ai/docs/reference/search-api-guide-for-coding-agents
- 端点：POST {api_base}/search
- 鉴权：x-api-key: <API_KEY>（文档示例也接受 Authorization: Bearer，两者都发以兼容）
- 免费额度：每月 $10 额度
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from trendradar.crawler.search.providers.common import (
    HttpSearchProvider,
    normalize_domains,
    to_iso,
)
from trendradar.storage.base import SearchItem


class ExaSearchProvider(HttpSearchProvider):
    """Exa 语义搜索引擎插件"""

    name: str = "exa"
    # Exa 接受自然语言长句，长度放宽
    max_query_length: int = 1000
    key_hint: str = (
        "请在 config.yaml 的 web_search.providers.exa.api_key "
        "或环境变量 EXA_API_KEY 中填写"
    )

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
        }

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        base = self.api_base or "https://api.exa.ai"
        body: Dict[str, Any] = {
            "query": query,
            "type": str(self.provider_config.get("type", "auto") or "auto"),
            "numResults": min(25, count),
            # highlights 是 Exa 推荐的输出形态：按查询相关性挑选的页面摘录
            "contents": {"highlights": True},
        }

        # Exa 用 ISO 8601 的 startPublishedDate 做发布时间下限
        cutoff = self._cutoff_date(freshness_days, reference_date)
        if cutoff is not None:
            body["startPublishedDate"] = cutoff.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        domains = normalize_domains(exclude_sites)
        if domains:
            body["excludeDomains"] = domains

        return "POST", f"{base}/search", body, None

    def _parse_response(self, data: Dict[str, Any], query: str) -> List[SearchItem]:
        raw_results = data.get("results") or []
        if not isinstance(raw_results, list):
            return []

        items: List[SearchItem] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue

            url = str(entry.get("url") or entry.get("id") or "").strip()
            title = str(entry.get("title") or "").strip()
            if not title and not url:
                continue
            if not title:
                title = url

            highlights = entry.get("highlights")
            snippet = ""
            if isinstance(highlights, list):
                snippet = " ".join(str(h).strip() for h in highlights if str(h).strip())

            text = str(entry.get("text") or "").strip()

            # Exa 可能返回 score，缺失时保持 0 以跳过本地质量分门槛
            try:
                raw_score = float(entry.get("score") or 0.0)
            except (TypeError, ValueError):
                raw_score = 0.0
            score = round(min(1.0, max(0.0, raw_score)), 4)

            items.append(
                SearchItem(
                    title=title,
                    topic_id="",
                    url=url,
                    query=query,
                    provider=self.name,
                    snippet=snippet,
                    summary=snippet,
                    content=text,
                    site_name="",
                    published_at=to_iso(entry.get("publishedDate")),
                    score=score,
                    raw_score=raw_score,
                    authority=-1,
                )
            )

        return items

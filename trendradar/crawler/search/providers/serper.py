# coding=utf-8
"""
Serper.dev 联网搜索引擎插件

文档：https://serper.dev
- 端点：POST {api_base}/search
- 鉴权：X-API-KEY: <API_KEY>（注意不是 Bearer）
- 免费额度：一次性 2,500 次查询（注册免绑卡）
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from trendradar.crawler.search.providers.common import (
    HttpSearchProvider,
    normalize_domains,
    to_iso,
)
from trendradar.storage.base import SearchItem


class SerperSearchProvider(HttpSearchProvider):
    """Serper（Google SERP）搜索引擎插件"""

    name: str = "serper"
    max_query_length: int = 300
    key_hint: str = (
        "请在 config.yaml 的 web_search.providers.serper.api_key "
        "或环境变量 SERPER_API_KEY 中填写"
    )

    def _auth_headers(self) -> Dict[str, str]:
        return {"X-API-KEY": self.api_key}

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        base = self.api_base or "https://google.serper.dev"
        body: Dict[str, Any] = {
            "q": query,
            "num": min(100, count),
            "gl": str(self.provider_config.get("gl", "cn") or "cn"),
            "hl": str(self.provider_config.get("hl", "zh-cn") or "zh-cn"),
        }

        # Google 时间范围参数 tbs：qdr:d/w/m/y 或 qdr:dN
        if freshness_days > 0:
            if freshness_days <= 1:
                body["tbs"] = "qdr:d"
            elif freshness_days <= 7:
                body["tbs"] = "qdr:w"
            elif freshness_days <= 31:
                body["tbs"] = "qdr:m"
            else:
                body["tbs"] = "qdr:y"

        # Serper 走 Google 语法，直接拼 -site: 操作符；本地漏斗仍会兜底过滤
        for site in normalize_domains(exclude_sites):
            if f"-site:{site}" not in body["q"].lower():
                body["q"] = f"{body['q']} -site:{site}"

        return "POST", f"{base}/search", body, None

    def _parse_response(self, data: Dict[str, Any], query: str) -> List[SearchItem]:
        items: List[SearchItem] = []

        # 优先取 news 结果（含发布时间），没有再退回 organic
        raw_results: List[Any] = []
        for key in ("news", "organic"):
            value = data.get(key)
            if isinstance(value, list) and value:
                raw_results = value
                break

        for entry in raw_results:
            if not isinstance(entry, dict):
                continue

            url = str(entry.get("link") or entry.get("url") or "").strip()
            title = str(entry.get("title") or "").strip()
            if not title and not url:
                continue
            if not title:
                title = url

            snippet = str(entry.get("snippet") or entry.get("description") or "").strip()

            # Serper 不返回相关性评分。score/raw_score 保持 0，
            # 让本地漏斗跳过质量分门槛（config 里的 min_score 是按 DeepSeek 标定的，
            # 套到其他引擎上会误杀），改由 published_at 排序 + max_items 截断控制数量。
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
                    site_name=str(entry.get("source") or "").strip(),
                    published_at=to_iso(entry.get("date")),
                    score=0.0,
                    raw_score=0.0,
                    authority=-1,
                )
            )

        return items

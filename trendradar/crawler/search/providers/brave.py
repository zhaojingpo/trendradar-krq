# coding=utf-8
"""
Brave Search 联网搜索引擎插件

文档：https://api-dashboard.search.brave.com/documentation/services/web-search
- 端点：GET {api_base}/res/v1/web/search
- 鉴权：X-Subscription-Token: <API_KEY>（注意不是 Bearer）
- 免费额度：每月 $5 额度（按 $5/千次约合 1,000 次查询）
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from trendradar.crawler.search.providers.common import HttpSearchProvider, to_iso
from trendradar.storage.base import SearchItem


class BraveSearchProvider(HttpSearchProvider):
    """Brave Search 搜索引擎插件"""

    name: str = "brave"
    max_query_length: int = 400
    key_hint: str = (
        "请在 config.yaml 的 web_search.providers.brave.api_key "
        "或环境变量 BRAVE_API_KEY 中填写"
    )

    def _auth_headers(self) -> Dict[str, str]:
        return {"X-Subscription-Token": self.api_key}

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        base = self.api_base or "https://api.search.brave.com"
        params: Dict[str, Any] = {
            "q": query,
            # Brave 单页最多 20 条
            "count": min(20, count),
            "country": str(self.provider_config.get("country", "CN") or "CN"),
            "search_lang": str(self.provider_config.get("search_lang", "zh-hans") or "zh-hans"),
            # 关掉查询词高亮标签，避免摘要里混入 <strong>
            "text_decorations": "false",
        }

        # Brave 原生时效参数：pd=24小时 pw=7天 pm=31天 py=一年
        if freshness_days > 0:
            if freshness_days <= 1:
                params["freshness"] = "pd"
            elif freshness_days <= 7:
                params["freshness"] = "pw"
            elif freshness_days <= 31:
                params["freshness"] = "pm"
            else:
                params["freshness"] = "py"

        # Brave 的 Web Search 没有排除域名参数（需 Goggles，属付费能力），
        # 排除域名交给本地漏斗按 URL 兜底过滤。

        return "GET", f"{base}/res/v1/web/search", {}, params

    def _parse_response(self, data: Dict[str, Any], query: str) -> List[SearchItem]:
        web = data.get("web") or {}
        raw_results = web.get("results") if isinstance(web, dict) else None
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

            description = str(entry.get("description") or "").strip()

            # extra_snippets 是 Brave 的特色：同页面的额外摘录
            extra = entry.get("extra_snippets")
            extra_text = ""
            if isinstance(extra, list):
                extra_text = "\n".join(str(s).strip() for s in extra if str(s).strip())

            summary = description
            if extra_text:
                summary = f"{description}\n{extra_text}".strip()

            # Brave 不返回相关性评分，保持 0 以跳过本地质量分门槛
            profile = entry.get("profile")
            site_name = ""
            if isinstance(profile, dict):
                site_name = str(profile.get("name") or profile.get("long_name") or "").strip()

            items.append(
                SearchItem(
                    title=title,
                    topic_id="",
                    url=url,
                    query=query,
                    provider=self.name,
                    snippet=description,
                    summary=summary,
                    content="",
                    site_name=site_name,
                    published_at=to_iso(entry.get("page_age") or entry.get("age")),
                    score=0.0,
                    raw_score=0.0,
                    authority=-1,
                )
            )

        return items

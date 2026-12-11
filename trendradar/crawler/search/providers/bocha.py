# coding=utf-8
"""
博查（Bocha）联网搜索引擎插件

文档：https://bocha-ai.feishu.cn/wiki/RXEOw02rFiwzGSkd9mUcqoeAnNK
- 端点：POST {api_base}/v1/web-search
- 鉴权：Authorization: Bearer <API_KEY>
- 免费额度：注册即领 1,000 次免费试用资源包（有效期 3 个月，免绑卡）
- 特点：中文新闻/医疗/消费类内容覆盖好，返回字段兼容 Bing Search API

与英文引擎的关键差异：
- 业务状态码在响应体的 code 字段，HTTP 状态可能仍是 200，需要单独判断
- 不返回相关性评分，score 统一填 0，避免 min_score 门槛误杀
- 时间过滤用 freshness 枚举（oneDay/oneWeek/oneMonth/oneYear），
  不用 after: 操作符
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from trendradar.crawler.search.base import SearchProviderError
from trendradar.crawler.search.providers.common import HttpSearchProvider, to_iso
from trendradar.storage.base import SearchItem


class BochaSearchProvider(HttpSearchProvider):
    """博查搜索引擎插件"""

    name: str = "bocha"
    max_query_length: int = 400
    key_hint: str = (
        "请在 config.yaml 的 web_search.providers.bocha.api_key "
        "或环境变量 BOCHA_API_KEY 中填写"
    )

    # 博查免费资源包单次最多返回 50 条
    MAX_COUNT: int = 50

    def _auth_headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    @staticmethod
    def _freshness_value(freshness_days: int) -> str:
        """把天数映射成博查的 freshness 枚举

        实测（2026-12-12）两个方向都会失效，必须靠调用方选对窗口：

        - 不传时间限制（noLimit）：按相关性排，返回的多是权重高的旧页面。
          '"珂芮绮" 胶原蛋白' 无限制 -> 全是 2026-03/04 的页面；
          同一 query 传 oneWeek -> 都是 2026-12-09 前后，且标题精准。
        - 传了过窄的窗口：窗口内确实没内容时，博查会强行返回近形词。
          '"珂蕾佳"' 传 oneMonth -> 跑偏成珂拉琪、温瑞康；
          同一 query 不传 -> 5 条全是珂蕾佳（天眼查/美博会/东方财富）。

        所以这里照常映射，稀疏对象请调用方把 ~Nd 设成 365 天左右，
        让博查有足够候选，再由 fetcher 的 is_within_days 本地过滤。
        """
        if freshness_days <= 0:
            return "noLimit"
        if freshness_days <= 1:
            return "oneDay"
        if freshness_days <= 7:
            return "oneWeek"
        if freshness_days <= 30:
            return "oneMonth"
        if freshness_days <= 365:
            return "oneYear"
        return "noLimit"

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        base = self.api_base or "https://api.bocha.cn"

        body: Dict[str, Any] = {
            "query": query,
            "count": max(1, min(self.MAX_COUNT, count)),
            "freshness": self._freshness_value(freshness_days),
            # summary=true 时多返回一段较长的文本摘要，AI 分析质量明显更好
            "summary": bool(self.provider_config.get("summary", True)),
        }

        # 博查没有原生的域名排除参数，exclude_sites 交给本地漏斗兜底过滤
        return "POST", f"{base}/v1/web-search", body, None

    def _parse_response(self, data: Dict[str, Any], query: str) -> List[SearchItem]:
        # 博查把业务状态放在 code 里，HTTP 200 也可能表示鉴权失败
        code = data.get("code")
        if code is not None:
            try:
                code_int = int(code)
            except (TypeError, ValueError):
                code_int = 0
            if code_int not in (0, 200):
                message = str(data.get("message") or data.get("msg") or "").strip()
                if code_int == 401:
                    raise SearchProviderError(
                        f"{self.name} API 密钥无效或已过期（code 401），请检查密钥配置"
                        + (f"（详情：{message}）" if message else ""),
                        status_code=401,
                        retryable=False,
                    )
                if code_int == 403:
                    raise SearchProviderError(
                        f"{self.name} 拒绝了本次访问（code 403），"
                        f"可能是免费资源包已用尽或已过期"
                        + (f"（详情：{message}）" if message else ""),
                        status_code=403,
                        retryable=False,
                    )
                if code_int == 429:
                    raise SearchProviderError(
                        f"{self.name} 搜索请求过于频繁（code 429），请稍后再试"
                        + (f"（详情：{message}）" if message else ""),
                        status_code=429,
                        retryable=True,
                    )
                raise SearchProviderError(
                    f"{self.name} 搜索请求失败（code {code_int}）"
                    + (f"（详情：{message}）" if message else ""),
                    status_code=code_int if 100 <= code_int <= 599 else None,
                    retryable=False,
                )

        payload = data.get("data")
        if not isinstance(payload, dict):
            return []

        web_pages = payload.get("webPages")
        if not isinstance(web_pages, dict):
            return []

        raw_results = web_pages.get("value") or []
        if not isinstance(raw_results, list):
            return []

        items: List[SearchItem] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue

            url = str(entry.get("url") or "").strip()
            title = str(entry.get("name") or "").strip()
            if not title and not url:
                continue
            if not title:
                title = url

            snippet = str(entry.get("snippet") or "").strip()
            summary = str(entry.get("summary") or "").strip()
            site_name = str(entry.get("siteName") or "").strip()

            items.append(
                SearchItem(
                    title=title,
                    topic_id="",
                    url=url,
                    query=query,
                    provider=self.name,
                    snippet=snippet or summary,
                    summary=summary or snippet,
                    content="",
                    site_name=site_name,
                    published_at=to_iso(entry.get("datePublished") or entry.get("dateLastCrawled")),
                    # 博查不返回相关性评分，保持 0 让本地漏斗跳过质量分门槛
                    score=0.0,
                    raw_score=0.0,
                    authority=-1,
                )
            )

        return items

# coding=utf-8
"""
免费搜索引擎插件的公共基类

Tavily / Serper / Brave / Exa 这类引擎与 DeepSeek 的差异：
- 不支持 DeepSeek 的 after:/site: 查询操作符，日期与域名过滤改用各自的原生参数
- 多数不返回相关性评分，score 统一填 0，由本地漏斗跳过质量分门槛
- 鉴权方式各不相同（Bearer / X-API-KEY / X-Subscription-Token / x-api-key）

本模块把「建会话、限次重试、错误翻译、时间归一化」抽出来，
各引擎子类只需实现 _build_request() 与 _parse_response()。
"""

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from trendradar.crawler.search.base import (
    BaseSearchProvider,
    FetchedPage,
    SearchProviderError,
)
from trendradar.storage.base import SearchItem

# 可重试的 HTTP 状态码
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

# 统一的日期输出格式（本地漏斗用 datetime.fromisoformat 解析）
_ISO_FMT = "%Y-%m-%dT%H:%M:%S"


def to_iso(value: Any) -> str:
    """把各引擎五花八门的时间字段归一化为 ISO 8601 字符串

    无法解析时返回空字符串（本地漏斗对空时间默认保留，不会误杀）。
    """
    if not value:
        return ""

    if isinstance(value, datetime):
        dt = value
        return dt.replace(tzinfo=None).strftime(_ISO_FMT)

    text = str(value).strip()
    if not text:
        return ""

    # 1) 直接是 ISO / RFC3339
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None).strftime(_ISO_FMT)
    except ValueError:
        pass

    # 2) 常见英文日期写法
    for fmt in (
        "%b %d, %Y",          # Dec 10, 2026（Serper）
        "%d %b %Y",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%b %d, %Y %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt).strftime(_ISO_FMT)
        except ValueError:
            continue

    # 3) RFC 2822（如 Fri, 11 Dec 2026 07:00:00 GMT）
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(text)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt.strftime(_ISO_FMT)
    except Exception:
        pass

    # 4) 相对时间（如 Brave 的 "2 days ago" / "3 hours ago"）
    lowered = text.lower()
    units = (
        ("minute", 1 / 1440),
        ("hour", 1 / 24),
        ("day", 1.0),
        ("week", 7.0),
        ("month", 30.0),
        ("year", 365.0),
    )
    for word, days in units:
        if word in lowered:
            num = ""
            for ch in lowered:
                if ch.isdigit():
                    num += ch
                elif num:
                    break
            if num:
                try:
                    delta = timedelta(days=float(num) * days)
                    return (datetime.now() - delta).strftime(_ISO_FMT)
                except (ValueError, OverflowError):
                    pass
            break

    return ""


def site_name_from_url(url: str) -> str:
    """从 URL 提取站点名兜底（去掉 www.）"""
    if not url:
        return ""
    try:
        from urllib.parse import urlparse

        host = (urlparse(url).hostname or "").strip()
        if host.lower().startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def normalize_domains(raw_sites: Optional[List[str]], limit: int = 50) -> List[str]:
    """把各种写法的站点过滤条件统一成纯域名列表

    兼容 ``example.com`` / ``site:example.com`` / ``-site:example.com`` /
    ``https://www.example.com/path`` 等写法，供引擎原生参数与查询操作符使用。
    """
    result: List[str] = []
    for raw in raw_sites or []:
        site = str(raw or "").strip().lower()
        if not site:
            continue
        if site.startswith("-site:"):
            site = site[6:].strip()
        elif site.startswith("site:"):
            site = site[5:].strip()
        if "://" in site:
            from urllib.parse import urlparse

            site = urlparse(site).hostname or ""
        site = site.split("/", 1)[0].split("?", 1)[0].strip().strip(".")
        if site and site not in result:
            result.append(site)
        if len(result) >= limit:
            break
    return result


class HttpSearchProvider(BaseSearchProvider):
    """基于 HTTP 的搜索引擎插件公共基类"""

    name: str = "http-base"
    max_query_length: int = 400
    supports_fetch: bool = False
    supports_date_operator: bool = False

    # 子类可覆盖：密钥缺失时的中文提示
    key_hint: str = "请在 config.yaml 的 web_search.providers.<引擎>.api_key 或对应环境变量中填写"

    def __init__(
        self,
        provider_config: Dict[str, Any],
        timeout: int = 20,
        max_retries: int = 2,
        use_proxy: bool = False,
        proxy_url: str = "",
    ):
        super().__init__(
            provider_config=provider_config,
            timeout=timeout,
            max_retries=max_retries,
            use_proxy=use_proxy,
            proxy_url=proxy_url,
        )
        self.api_key: str = str(self.provider_config.get("api_key", "") or "").strip()
        self.api_base: str = str(self.provider_config.get("api_base", "") or "").strip().rstrip("/")
        self.session: requests.Session = self._create_session()

    # ------------------------------------------------------------------ 会话

    def _create_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": "TrendRadar-WebSearch/1.0",
            }
        )
        if self.use_proxy and self.proxy_url:
            session.proxies = {"http": self.proxy_url, "https": self.proxy_url}
        return session

    # ------------------------------------------------------------------ 校验

    def validate_config(self) -> Tuple[bool, str]:
        if not self.api_key:
            return False, f"未配置 {self.name} 搜索引擎密钥，{self.key_hint}"
        return True, ""

    # ------------------------------------------------------------------ 请求

    def _auth_headers(self) -> Dict[str, str]:
        """子类实现：返回鉴权请求头"""
        raise NotImplementedError

    def _build_request(
        self,
        query: str,
        count: int,
        freshness_days: int,
        exclude_sites: Optional[List[str]],
        reference_date: Optional[datetime],
    ) -> Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]]]:
        """子类实现：返回 (method, url, json_body, params)

        method 为 POST 时用 json_body，为 GET 时用 params。
        """
        raise NotImplementedError

    def _parse_response(self, data: Dict[str, Any], query: str) -> List[SearchItem]:
        """子类实现：把引擎返回的 JSON 转为 SearchItem 列表"""
        raise NotImplementedError

    def _extract_error_detail(self, response: requests.Response) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                err = payload.get("error")
                if isinstance(err, dict):
                    msg = err.get("message") or err.get("detail")
                    if msg:
                        return str(msg).strip()
                for key in ("message", "detail", "msg", "error"):
                    val = payload.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
        except Exception:
            pass
        text = (response.text or "").strip()
        return text[:160] if text else ""

    def _request(
        self,
        method: str,
        url: str,
        json_body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """发起请求并统一处理重试与错误翻译"""
        headers = dict(self._auth_headers())
        if method.upper() == "POST":
            headers["Content-Type"] = "application/json"

        total_attempts = self.max_retries + 1

        for attempt in range(total_attempts):
            try:
                if method.upper() == "POST":
                    response = self.session.post(
                        url, json=json_body, headers=headers, timeout=self.timeout
                    )
                else:
                    response = self.session.get(
                        url, params=params, headers=headers, timeout=self.timeout
                    )
            except requests.Timeout:
                if attempt < self.max_retries:
                    wait = float(2**attempt)
                    print(
                        f"[联网搜索] {self.name} 搜索超时（{self.timeout}秒），"
                        f"等待 {wait:.1f} 秒后第 {attempt + 1}/{self.max_retries} 次重试..."
                    )
                    time.sleep(wait)
                    continue
                raise SearchProviderError(
                    f"{self.name} 搜索请求超时（超过 {self.timeout} 秒），请检查网络或调大超时时间",
                    status_code=None,
                    retryable=True,
                )
            except requests.ConnectionError as e:
                if attempt < self.max_retries:
                    wait = float(2**attempt)
                    print(
                        f"[联网搜索] 连接 {self.name} 服务失败，"
                        f"等待 {wait:.1f} 秒后第 {attempt + 1}/{self.max_retries} 次重试..."
                    )
                    time.sleep(wait)
                    continue
                raise SearchProviderError(
                    f"无法连接到 {self.name} 服务（{e}），请检查网络或代理设置",
                    status_code=None,
                    retryable=True,
                )
            except requests.RequestException as e:
                raise SearchProviderError(
                    f"{self.name} 网络请求异常：{e}", status_code=None, retryable=False
                )

            status = response.status_code

            if status == 200:
                try:
                    data = response.json()
                except ValueError as e:
                    raise SearchProviderError(
                        f"{self.name} 返回的数据格式无法解析：{e}",
                        status_code=status,
                        retryable=False,
                    )
                if not isinstance(data, dict):
                    raise SearchProviderError(
                        f"{self.name} 返回的数据结构异常，请稍后重试",
                        status_code=status,
                        retryable=False,
                    )
                return data

            if status in RETRYABLE_STATUS_CODES:
                if attempt < self.max_retries:
                    wait = float(2**attempt)
                    reason = "请求过于频繁（限流）" if status == 429 else f"服务暂时不可用（HTTP {status}）"
                    print(
                        f"[联网搜索] {self.name} {reason}，"
                        f"等待 {wait:.1f} 秒后第 {attempt + 1}/{self.max_retries} 次重试..."
                    )
                    time.sleep(wait)
                    continue
                if status == 429:
                    raise SearchProviderError(
                        f"{self.name} 搜索请求过于频繁，多次重试后仍被限流，"
                        f"可能是免费额度已用尽或触发频率限制，请稍后再试",
                        status_code=429,
                        retryable=True,
                    )
                raise SearchProviderError(
                    f"{self.name} 服务暂时异常（HTTP {status}），多次重试后仍失败",
                    status_code=status,
                    retryable=True,
                )

            detail = self._extract_error_detail(response)
            suffix = f"（详情：{detail}）" if detail else ""

            if status == 401:
                raise SearchProviderError(
                    f"{self.name} API 密钥无效或已过期（HTTP 401），请检查密钥配置{suffix}",
                    status_code=401,
                    retryable=False,
                )
            if status == 402:
                raise SearchProviderError(
                    f"{self.name} 账户余额或免费额度不足（HTTP 402），请充值或等待额度重置{suffix}",
                    status_code=402,
                    retryable=False,
                )
            if status == 403:
                raise SearchProviderError(
                    f"{self.name} 拒绝了本次访问（HTTP 403），"
                    f"可能是密钥权限不足或免费额度已用尽{suffix}",
                    status_code=403,
                    retryable=False,
                )
            if status == 404:
                raise SearchProviderError(
                    f"{self.name} 接口地址不存在（HTTP 404），请检查 api_base 配置：{url}{suffix}",
                    status_code=404,
                    retryable=False,
                )
            if status == 422:
                raise SearchProviderError(
                    f"{self.name} 查询参数不被接受（HTTP 422）{suffix}",
                    status_code=422,
                    retryable=False,
                )

            raise SearchProviderError(
                f"{self.name} 搜索请求失败（HTTP {status}）{suffix}",
                status_code=status,
                retryable=False,
            )

        raise SearchProviderError(
            f"{self.name} 多次重试后仍失败", status_code=None, retryable=True
        )

    # ------------------------------------------------------------------ 查询

    def _clean_query(self, query: str) -> str:
        text = " ".join((query or "").split()).strip()
        if not text:
            raise SearchProviderError(
                "搜索词不能为空，请检查搜索任务配置", status_code=400, retryable=False
            )
        if len(text) > self.max_query_length:
            text = text[: self.max_query_length].strip()
        return text

    @staticmethod
    def _cutoff_date(freshness_days: int, reference_date: Optional[datetime]) -> Optional[datetime]:
        if freshness_days <= 0:
            return None
        ref = reference_date if reference_date is not None else datetime.now()
        return ref - timedelta(days=freshness_days)

    def search(
        self,
        query: str,
        count: int = 10,
        *,
        topic_id: str = "",
        topic_name: str = "",
        ori_question: Optional[str] = None,
        freshness_days: int = 0,
        need_content: bool = False,
        exclude_sites: Optional[List[str]] = None,
        reference_date: Optional[datetime] = None,
    ) -> List[SearchItem]:
        valid, err_msg = self.validate_config()
        if not valid:
            raise SearchProviderError(err_msg, status_code=None, retryable=False)

        prepared = self._clean_query(query)
        method, url, json_body, params = self._build_request(
            query=prepared,
            count=max(1, min(50, int(count))),
            freshness_days=freshness_days,
            exclude_sites=exclude_sites,
            reference_date=reference_date,
        )

        data = self._request(method, url, json_body=json_body, params=params)
        items = self._parse_response(data, prepared)

        for item in items:
            item.topic_id = topic_id
            item.topic_name = topic_name
            item.query = prepared
            item.provider = self.name
            if not item.site_name:
                item.site_name = site_name_from_url(item.url)

        return items

    def fetch(self, url: str) -> FetchedPage:
        raise SearchProviderError(
            f"搜索引擎 '{self.name}' 不支持抓取网页正文", status_code=None, retryable=False
        )

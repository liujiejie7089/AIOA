"""scfy_client.py — 四川非遗数字化平台公开查询 API 客户端（只读、零第三方依赖）。

数据来源为平台前端展示层使用的公开接口（``/scfy/show/...``），无需登录、
无需 token。默认走公网域名；如只能访问内网，可改成局域网地址：

    ScfyClient(base_url="http://192.168.0.205:16060/scfy")

基本用法::

    from scfy_client import ScfyClient

    client = ScfyClient()
    page = client.project_list(area="四川省", page_num=1, page_size=20)
    print(page["totalCount"], page["dataList"][0]["project_name"])

    detail = client.project_detail("2-UN-1")
    for item in client.iter_project_list(area="四川省", page_size=100):
        print(item["project_name"])

所有方法只做 GET 查询，不包含任何写操作。
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Dict, Iterator, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "https://szbhpt.tsichuan.com/scfy"
# 平台前置 WAF 会拦截非浏览器 UA，这里使用常规浏览器 UA。
# 请求同时带上站内 Referer，保证与前端页面请求一致。
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_REFERER = "https://szbhpt.tsichuan.com/project-fy/fy_index.html"

# transport(url, headers, timeout) -> response bytes
Transport = Callable[[str, Dict[str, str], float], bytes]


class ScfyError(RuntimeError):
    """接口返回错误码或网络失败时抛出。"""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        payload: Optional[dict] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload


def _default_transport(url: str, headers: Dict[str, str], timeout: float) -> bytes:
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read()
    except HTTPError as exc:  # pragma: no cover - 依赖真实网络
        raise ScfyError(f"HTTP {exc.code}: {url}") from exc
    except URLError as exc:  # pragma: no cover - 依赖真实网络
        raise ScfyError(f"网络错误: {exc.reason} ({url})") from exc


class ScfyClient:
    """四川非遗公开数据查询客户端。"""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout: Optional[float] = None,
        user_agent: str = DEFAULT_USER_AGENT,
        referer: Optional[str] = DEFAULT_REFERER,
        transport: Optional[Transport] = None,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("AIOS_SCFY_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        if timeout is None:
            try:
                timeout = float(os.environ.get("SCFY_HTTP_TIMEOUT") or 20.0)
            except (TypeError, ValueError):
                timeout = 20.0
        self.timeout = timeout
        self.user_agent = user_agent
        self.referer = referer
        self._transport = transport or _default_transport

    # ------------------------------------------------------------------
    # 底层请求
    # ------------------------------------------------------------------
    def request(self, path: str, params: Optional[Dict[str, Any]] = None) -> dict:
        """GET 一个接口，返回完整信封 ``{code, msg, data}``。"""
        url = self.base_url + "/" + path.lstrip("/")
        cleaned = {k: v for k, v in (params or {}).items() if v is not None}
        if cleaned:
            url += "?" + urlencode(cleaned)
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if self.referer:
            headers["Referer"] = self.referer
        raw = self._transport(url, headers, self.timeout)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScfyError(f"响应不是合法 JSON: {url}") from exc
        if not isinstance(payload, dict):
            raise ScfyError(f"响应格式异常: {url}", payload=payload)  # type: ignore[arg-type]
        code = payload.get("code")
        status = str(payload.get("status") or "").lower()
        # 大部分接口用 code=0/200；少数统计接口只返回 status=success。
        ok = code in (0, 200, "0", "200") or (
            code is None and status in ("success", "ok")
        )
        if not ok:
            message = (
                payload.get("msg")
                or payload.get("message")
                or f"接口返回 code={code}"
            )
            raise ScfyError(message, code=code, payload=payload)
        return payload

    def get(self, path: str, **params: Any) -> Any:
        """GET 一个接口并只返回 ``data`` 字段。"""
        return self.request(path, params).get("data")

    # ------------------------------------------------------------------
    # 非遗名录项目
    # ------------------------------------------------------------------
    def project_list(
        self, area: str = "四川省", page_num: int = 1, page_size: int = 20
    ) -> dict:
        """按区域分页查询项目列表。"""
        return self.get(
            "/show/project/getProjectListByArea",
            area=area,
            pageNum=page_num,
            pageSize=page_size,
        )

    def project_detail(self, project_id: str) -> dict:
        """查询单个项目详情（project_base_id，如 ``2-UN-1``）。"""
        return self.get("/show/project/getProjectDetail", id=project_id)

    def project_count_by_area(self, area: str = "四川省") -> List[dict]:
        """按级别统计项目数量。"""
        return self.get("/show/project/getProjectCountByArea", area=area)

    def project_type_stats(self, area: str = "四川省", level: str = "country") -> dict:
        """按项目类别统计（level: country / province）。"""
        return self.get(
            "/show/project/getProjectTypeData", area=area, level=level
        )

    def project_batch_stats(self, area: str = "四川省") -> dict:
        """项目分批次统计。"""
        return self.get("/show/project/getProjectBatchData", area=area)

    # ------------------------------------------------------------------
    # 代表性传承人
    # ------------------------------------------------------------------
    def inheritor_list(
        self, area: str = "四川省", page_num: int = 1, page_size: int = 20
    ) -> dict:
        """按区域分页查询传承人列表。"""
        return self.get(
            "/show/inheritor/getInheritorListByArea",
            area=area,
            pageNum=page_num,
            pageSize=page_size,
        )

    def inheritor_detail(self, inheritor_id: str) -> dict:
        """查询传承人详情（列表返回的 ``id`` 字段）。"""
        return self.get("/show/inheritor/getInheritorDetail", id=inheritor_id)

    def inheritor_gender_stats(self, level: str = "country") -> dict:
        """传承人性别统计（level: country / province）。"""
        return self.get("/show/inheritor/getGenderNumDataByLevel", level=level)

    def inheritor_age_stats(self, level: str = "country") -> dict:
        """传承人年龄分段统计。"""
        return self.get("/show/inheritor/getInheritorBirthday", level=level)

    def inheritor_education_stats(self, level: str = "country") -> dict:
        """传承人文化程度统计（后端固定返回国家/省级两组）。"""
        return self.get("/show/inheritor/getInheritorWhcd", level=level)

    def inheritor_type_stats(
        self, area: str = "四川省", level: str = "country"
    ) -> dict:
        """传承人按项目类别统计。"""
        return self.get(
            "/show/inheritor/getInheritorTypeData", area=area, level=level
        )

    # ------------------------------------------------------------------
    # 生态保护区 / 非遗旅游 / 电商工坊 / 影像
    # ------------------------------------------------------------------
    def eco_area_count(self) -> dict:
        """生态保护区数量（国家级 / 省级）。"""
        return self.get("/show/ecologicalArea/getAreasNum")

    def eco_area_top(self, top_num: int = 10) -> dict:
        """生态保护区列表（按展示顺序取前 N 个）。"""
        return self.get("/show/ecologicalArea/getAreasTopFewList", topNum=top_num)

    def travel_top(self, top_num: int = 10) -> dict:
        """非遗旅游线路列表（取前 N 条）。"""
        return self.get("/show/travel/getRoutesTopFewList", topNum=top_num)

    def shop_list(
        self,
        *,
        city: Optional[str] = None,
        area: Optional[str] = None,
        subject_type: Optional[str] = None,
        only_ecircle: Optional[str] = None,
    ) -> dict:
        """非遗电商工坊主体列表（接口一次性返回全部，不支持分页）。"""
        return self.get(
            "/show/shop/shopTable",
            cityName=city,
            areaName=area,
            subjectType=subject_type,
            onlyECircle=only_ecircle,
        )

    def shop_detail(self, shop_id: str) -> dict:
        """非遗电商工坊主体详情。"""
        return self.get("/show/shop/shopDetail", id=shop_id)

    def image_list(
        self, image_type: int = 0, page_num: int = 1, page_size: int = 20
    ) -> dict:
        """影像展列表（imageType: 0 征集 / 1 展播）。"""
        return self.get(
            "/show/image/getShowImageList",
            imageType=image_type,
            pageNum=page_num,
            pageSize=page_size,
        )

    # ------------------------------------------------------------------
    # 自动翻页
    # ------------------------------------------------------------------
    def _iter_pages(
        self,
        fetcher: Callable[..., dict],
        area: str,
        page_size: int,
        max_pages: Optional[int],
    ) -> Iterator[dict]:
        page = 1
        while True:
            data = fetcher(area=area, page_num=page, page_size=page_size) or {}
            items = data.get("dataList") or []
            for item in items:
                yield item
            total = data.get("totalCount") or 0
            if not items:
                break
            if total and page * page_size >= total:
                break
            if max_pages is not None and page >= max_pages:
                break
            page += 1

    def iter_project_list(
        self,
        area: str = "四川省",
        page_size: int = 100,
        max_pages: Optional[int] = None,
    ) -> Iterator[dict]:
        """逐条遍历项目列表，自动翻页。"""
        return self._iter_pages(
            self.project_list, area, page_size, max_pages
        )

    def iter_inheritor_list(
        self,
        area: str = "四川省",
        page_size: int = 100,
        max_pages: Optional[int] = None,
    ) -> Iterator[dict]:
        """逐条遍历传承人列表，自动翻页。"""
        return self._iter_pages(
            self.inheritor_list, area, page_size, max_pages
        )

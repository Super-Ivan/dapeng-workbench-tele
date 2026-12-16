"""公共分页 `paginate` 的契约锁定测试（B）。

锁定的三件事：

1. **每页上限是「每端点策略」，不是全局常量**：heavy 端点（片区动态事件 / 采集批次
   历史 / 积分历史）上限 100，标准列表端点上限 200 —— 由 OpenAPI schema 逐端点锁定
   default / maximum / minimum 三个数值（改数值或删 `ge=1` 即红）。
2. **`total` 是满足筛选的总数**（非本页条数）：`page=2` 时 total 不变。
3. **排序末位是唯一 tiebreaker（id）**：同到期日的行顺序确定，翻页不重复、不漏行。

默认值也一并锁定：标准端点 20、存量合同列表 50、heavy 端点 20。
"""

from __future__ import annotations

from datetime import date, timedelta

#: 端点 → (page_size 默认值, page_size 上限)。逐端点列出，证明数值未被统一/改动。
EXPECTED_PAGE_SIZE = {
    "/api/opportunities": (20, 200),
    "/api/customers": (20, 200),
    "/api/visits": (20, 200),
    "/api/follow-ups": (20, 200),
    "/api/contracts": (50, 200),
    "/api/monitor/events": (20, 100),
    "/api/monitor/status": (20, 100),
    "/api/scores/history": (20, 100),
}


def _page_size_schema(
    api, path: str, method: str = "get"
) -> tuple[int | None, int | None, int | None]:
    """从 OpenAPI schema 取某端点 page_size 的 (default, maximum, minimum)。"""
    spec = api.get("/openapi.json").json()
    params = spec["paths"][path][method]["parameters"]
    for param in params:
        if param["name"] == "page_size":
            schema = param["schema"]
            return schema.get("default"), schema.get("maximum"), schema.get("minimum")
    raise AssertionError(f"{path} 没有 page_size 查询参数")


def _contract(api, name: str, *, days: int = 100) -> int:
    resp = api.post(
        "/api/contracts",
        json={
            "customer_name": f"客户{name}",
            "contract_name": f"合同{name}",
            "expiry_date": (date.today() + timedelta(days=days)).isoformat(),
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


class TestPageSizePolicy:
    def test_defaults_and_limits_unchanged_per_endpoint(self, api):
        """逐端点锁定 page_size 的默认值、上限与下限（数值不得统一、不得改动，`ge=1` 不得删）。"""
        for path, expected in EXPECTED_PAGE_SIZE.items():
            default, maximum, minimum = _page_size_schema(api, path)
            assert (default, maximum) == expected, (
                f"{path}: 实际 (default, maximum)=({default}, {maximum}) != 期望 {expected}"
            )
            assert minimum == 1, f"{path}: page_size 下限应为 1（ge=1），实际 {minimum}"

    def test_standard_endpoints_accept_200_reject_201(self, api, seed_org):
        for path, (_, maximum) in EXPECTED_PAGE_SIZE.items():
            if maximum != 200:
                continue
            ok = api.get(path, params={"page_size": 200})
            assert ok.status_code == 200, f"{path}: {ok.text}"
            over = api.get(path, params={"page_size": 201})
            assert over.status_code == 422, f"{path} 应拒绝 page_size=201"

    def test_heavy_endpoints_accept_100_reject_101(self, api, seed_org):
        for path, (_, maximum) in EXPECTED_PAGE_SIZE.items():
            if maximum != 100:
                continue
            ok = api.get(path, params={"page_size": 100})
            assert ok.status_code == 200, f"{path}: {ok.text}"
            over = api.get(path, params={"page_size": 101})
            assert over.status_code == 422, f"{path} 应拒绝 page_size=101"


class TestPaginationSemantics:
    def test_total_is_filtered_total_not_page_size(self, api):
        for index in range(5):
            _contract(api, f"分页{index}")
        page1 = api.get("/api/contracts", params={"page_size": 2, "page": 1}).json()
        page2 = api.get("/api/contracts", params={"page_size": 2, "page": 2}).json()
        assert page1["total"] == page2["total"] == 5, "total 是筛选总数，与页码无关"
        assert len(page1["items"]) == 2
        assert len(page2["items"]) == 2

    def test_out_of_range_page_empty_but_total_kept(self, api):
        for index in range(3):
            _contract(api, f"越界{index}")
        body = api.get("/api/contracts", params={"page": 9999, "page_size": 20}).json()
        assert body["items"] == []
        assert body["total"] == 3, "越界页 items 为空，但 total 仍是筛选总数"

    def test_sort_tiebreaker_stable_across_pages(self, api):
        """同一到期日的行，顺序由唯一 tiebreaker（id）决定：翻页不重复、不漏行。"""
        ids = [_contract(api, f"稳定{index}") for index in range(5)]  # 同到期日
        seen: list[int] = []
        for page in (1, 2, 3):
            body = api.get(
                "/api/contracts",
                params={"page_size": 2, "page": page, "status": "all"},
            ).json()
            seen += [item["id"] for item in body["items"]]
        assert seen == sorted(ids), "同到期日行按 id 升序、翻页不重复不漏行"

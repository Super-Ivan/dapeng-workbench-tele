"""守卫：所有写端点（POST / PUT / PATCH / DELETE）都显式 `db.commit()`。

约定见 `app/routers/__init__.py`。

## 为什么用 AST + 真实路由表，而不是在源码里找子串 `"db.commit()"`

子串匹配会被 **docstring / 注释** 骗过 —— 例如 `app/routers/ingest.py` 的模块文档里
就白纸黑字写着 `db.commit()`。从 FastAPI 的**真实路由表**出发、用 AST 在端点函数体里
找真正的调用表达式，则：新增写端点会被自动纳入检查（漏提交即红），而文档/注释不会
误报。

## 它不能保证什么

只断言「端点函数体里存在一次 `.commit()` 调用」，不校验调用位置是否在写入之后、
也不覆盖「把提交藏进另一个模块级 helper」这类间接写法。若将来真出现这种写法，测试
会红 —— 届时要么把提交就近写回端点，要么把该端点加进 `_EXEMPT` 并写明理由。
"""

from __future__ import annotations

import ast
import inspect

from app.main import app

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: 显式豁免（key = "METHOD 路径"）：端点自身不持有请求会话，库写入发生在**独立会话**
#: 里且已提交；无需、也无从在路由层 `db.commit()`。理由见 `app/routers/__init__.py`
#: 的「例外」段。
_EXEMPT: dict[str, str] = {
    "POST /api/auth/login": "审计走独立会话（record_audit 未传 db）已提交；会话不落库",
    "POST /api/auth/logout": "审计走独立会话已提交；会话不落库",
}


def _route_explicitly_commits(endpoint: object) -> bool:
    """端点函数体里是否存在真实的 `.commit()` 调用（AST 判定，忽略注释/字符串）。"""
    tree = ast.parse(inspect.getsource(endpoint))  # type: ignore[arg-type]
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "commit":
                return True
    return False


def _iter_api_routes() -> list[object]:
    """拍平应用路由，取出全部 `APIRoute`（方法与端点在同一个对象上）。

    之所以要递归：本仓库环境的 FastAPI 版本（0.141.x）不再把 `include_router`
    的路由**拍平**进 `app.routes`，而是放一个 `_IncludedRouter` 包装对象（它自身
    没有 `methods`，真实路由在 `.original_router.routes` 里）。直接遍历 `app.routes`
    会一条都扫不到 —— 这正是下面那条防呆测试要拦住的假绿。
    """
    found: list[object] = []
    seen: set[int] = set()
    stack: list[object] = list(app.routes)
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if getattr(node, "methods", None) and getattr(node, "endpoint", None) is not None:
            found.append(node)  # 真正的 APIRoute
            continue
        # 容器：include_router 的包装（_IncludedRouter）或 Mount，继续下钻
        original = getattr(node, "original_router", None)
        nested = getattr(original, "routes", None) or getattr(node, "routes", None)
        if nested:
            stack.extend(nested)
    return found


def _write_routes() -> list[tuple[str, str, object]]:
    """从 FastAPI 的真实路由表列出全部写端点：`(方法, 路径, 处理函数)`。"""
    routes: list[tuple[str, str, object]] = []
    for route in _iter_api_routes():
        path = getattr(route, "path", None)
        endpoint = getattr(route, "endpoint", None)
        methods = getattr(route, "methods", None) or set()
        for method in sorted(methods & _WRITE_METHODS):
            routes.append((method, path, endpoint))
    return routes


def test_all_write_endpoints_explicitly_commit() -> None:
    missing: list[str] = []
    for method, path, endpoint in _write_routes():
        key = f"{method} {path}"
        if key in _EXEMPT:
            continue
        if not _route_explicitly_commits(endpoint):
            missing.append(f"{key}（{endpoint.__module__}.{endpoint.__name__}）")  # type: ignore[attr-defined]

    assert not missing, (
        "以下写端点没有显式 db.commit()（约定见 app/routers/__init__.py）：\n  - "
        + "\n  - ".join(missing)
    )


def test_write_routes_are_discovered() -> None:
    """防呆：路由枚举本身要能工作（否则上面的测试会因"没扫到"而假绿）。"""
    routes = _write_routes()
    assert len(routes) > 30, f"只扫到 {len(routes)} 个写端点，路由枚举可能失效"

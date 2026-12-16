"""业务异常。

服务层不直接依赖 FastAPI（`HTTPException`），而是抛这里定义的 `BusinessError`，
由 `main.py` 注册的处理器统一转成 JSON。好处有二：

1. 服务层可脱离 Web 框架测试；
2. **`field` 字段**让前端能把错误挂到具体表单字段上（如「该直销编码已存在」红框），
   而不是只在页面顶部弹一条不知道指哪儿的提示。
"""

from __future__ import annotations


class BusinessError(Exception):
    def __init__(
        self,
        detail: str,
        *,
        status_code: int = 400,
        field: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.field = field


class NotFoundError(BusinessError):
    def __init__(self, detail: str = "资源不存在", *, field: str | None = None) -> None:
        super().__init__(detail, status_code=404, field=field)


class ConflictError(BusinessError):
    def __init__(self, detail: str, *, field: str | None = None) -> None:
        super().__init__(detail, status_code=409, field=field)

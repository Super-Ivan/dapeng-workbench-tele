"""路由层约定（**本仓库唯一一处**，不要在每个 router 文件里复述）。

## 任何在请求内落库的端点都必须显式 `db.commit()`

判定口径是**行为**，不是方法：**任何在一次请求内落库的端点**都应在业务写入成功之后、
`return` 之前**显式**调用一次 `db.commit()`。这不仅包括 `POST` / `PUT` / `PATCH` /
`DELETE`，**也包括在读路径上写库的 `GET`**：

```python
result = some_service.write_something(db, payload, actor=principal.name)
db.commit()  # 成功响应必须等于已落盘
return result
```

> ⚠️ **方法型守卫不构成完整覆盖。** `backend/tests/test_write_endpoints_commit.py`
> 从真实路由表里挑出 `POST` / `PUT` / `PATCH` / `DELETE` 逐个断言——它**看不见**一个会
> 落库的 `GET`：方法上不是写端点，于是没有任何规矩覆盖它，守卫也永远扫不到它。判
> 「是不是写端点」要看它**有没有落库**，不看它**用什么方法**。
> 当前被它漏掉的是 `app/routers/score.py` 的 `GET /api/scores/overview` 与
> `GET /api/scores/trend`（`scope_type=group` 分支）：它们的**读路径**会重建派生行
> （`ensure_derived`），因此同样在 `return` 之前显式 `db.commit()`。

### 为什么

`get_db`（`app/database.py`）确实会在请求结束时 `commit()`，看起来多此一举。但那个
commit 发生在**依赖清理阶段** —— 也就是响应体已经构建、HTTP 200 即将发出的时刻。
若它在此时失败，调用方**已经拿到 200**，而数据没有落盘：调用方会认为写入成功、
不会重试，数据就静默丢了。

这个风险有真实事故背书：调试采集管道时观察到过一次「`/events` 返回 200、批次
`event_count` 记为 2，但库里 0 条、且 `sqlite_sequence` 无 id 空洞」（即从未提交，
而非提交后被删）。详见 `app/routers/ingest.py` 模块文档 —— 那里是这条纪律的源头。

在路由内显式提交，把「持久化成功」与「返回 200」绑成同一件事：提交失败会抛出并
变成 5xx，调用方据此重试。

### 风格

就近加，**不要包 `try/except`** —— 异常应由统一错误处理接管并回滚（`get_db` 的
`except` 分支已经 `rollback()`）。提交本身通过后，才去构建/回读响应。

## 例外：service 内部已提交时，不要重复提交

若某个写端点的库写入发生在**独立会话**里、且该会话已提交（例如 `app/services/audit.py`
的 `record_audit(db=None)` 走独立会话立即提交），则路由层**不要**再提交。当前唯一
的这类情况是 `app/routers/auth.py` 的 `POST /login` 与 `POST /logout`：它们不持有请求
会话（无 `db` 依赖），会话本身也不落库，只写一条已提交的审计 —— 因此无需、也无从
在路由里 `db.commit()`。守卫测试 `backend/tests/test_write_endpoints_commit.py` 对这两条
做了显式豁免。
"""

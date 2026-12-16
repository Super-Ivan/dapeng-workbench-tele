"""采集契约的自描述一致性与版本协商（ADR-008）。

## 这组测试守的是什么

ADR-008 把工作台定位为「契约定义者 + 纯展示框架」。这个定位带来一个**新的失败模式**：

> 契约改了，但"怎么接进来"的说明没跟上 —— 而过期是**静默的**。
> 看板空状态里的提示词、字段表、枚举值会悄悄变成错的，
> 直到有人照着它写采集器、发现对不上才暴露。

这个失败模式的可怕之处在于：**它不会让任何测试变红，也不会报错**。
所以这里用测试把"说明"与"实现"钉在一起。

## 三条防线

1. **字段表由代码生成** → 结构上不可能漂移（`_describe_model` 读 `model_fields`）
2. **每个字段必须有业务注解** → 新增字段时强制补文档，不会漏
3. **枚举值必须与 `app.enums` 一致** → 加一个事件类型时，契约说明同步更新
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.enums import Confidence, EventType, IngestStatus, SourceGroup
from app.schemas.ingest import (
    IngestEventsIn,
    IngestEventIn,
    IngestProjectsIn,
    IngestRunCreate,
    IngestRunFinish,
)
from app.services import ingest_contract

# ============================================================
# 一、字段表与模型一致（防漂移的第一条防线）
# ============================================================


def test_event_fields_match_model_exactly() -> None:
    """契约说明里的字段集必须与 Pydantic 模型**逐字一致**。

    这是防漂移的核心断言。字段表是从模型生成的，所以它**必然**通过 ——
    但如果有人改成手抄（比如为了加个"别名"），这条会立刻发现。
    """
    described = {
        field["name"]
        for field in ingest_contract.build_spec(base_url="http://x")["models"]["event"]
    }
    actual = set(IngestEventIn.model_fields.keys())

    assert described == actual, (
        f"契约说明与模型不一致。\n"
        f"只在说明里：{described - actual}\n"
        f"只在模型里：{actual - described}"
    )


@pytest.mark.parametrize(
    ("model", "key"),
    [
        (IngestRunCreate, "run_create"),
        (IngestEventIn, "event"),
        (IngestRunFinish, "run_finish"),
    ],
)
def test_required_flags_match_model(model, key: str) -> None:
    """必填性必须与模型一致 —— 说"可选"结果提交被 422 拒，是最招人烦的错误。"""
    spec = ingest_contract.build_spec(base_url="http://x")
    described = {field["name"]: field["required"] for field in spec["models"][key]}
    actual = {name: info.is_required() for name, info in model.model_fields.items()}
    assert described == actual, f"{key} 的必填性不一致"


@pytest.mark.parametrize(
    ("model", "key"),
    [
        (IngestRunCreate, "run_create"),
        (IngestEventIn, "event"),
        (IngestRunFinish, "run_finish"),
    ],
)
def test_length_constraints_match_model(model, key: str) -> None:
    """长度约束必须与模型一致 —— 说 ≤200 实际 ≤2000，会让对接方白做截断。"""
    spec = ingest_contract.build_spec(base_url="http://x")
    described = {field["name"]: field["max_length"] for field in spec["models"][key]}

    for name, value in described.items():
        info = model.model_fields[name]
        actual = ingest_contract._constraint(info, "max_length")
        assert value == actual, f"{key}.{name} 的 max_length 不一致：说明 {value}，实际 {actual}"


# ============================================================
# 二、每个字段必须有业务注解（防漂移的第二条防线）
# ============================================================


def test_every_event_field_has_a_note() -> None:
    """**新增字段时必须补注解** —— 这是本文件最有价值的一条。

    字段表是自动生成的（所以不会漏字段名），但**业务注解是手写的**。
    新增字段时若忘了补 `_FIELD_NOTES`，说明里就会出现一个只有名字、
    没有任何"谁负责算、坑在哪"的条目 —— 对接方看到它等于没看到。

    这条测试把"忘了写文档"从一个**静默的疏漏**变成**红灯**。
    """
    spec = ingest_contract.build_spec(base_url="http://x")
    missing = [
        field["name"]
        for field in spec["models"]["event"]
        if not field.get("note")
    ]
    assert not missing, (
        f"以下字段缺少业务注解，请补到 `services/ingest_contract.py` 的 `_FIELD_NOTES`：{missing}\n"
        "注解要回答两件事：谁负责算这个字段、坑在哪里。"
    )


def test_event_notes_mark_owner_for_matching_fields() -> None:
    """匹配产物类字段必须标明「由采集侧算」。

    这几个字段是整份契约里**最容易误解**的部分 —— 工作台不做匹配，
    但契约里又出现了这些字段，对接方很容易以为"工作台会填"。
    注解必须点明归属，否则等对接方写完才发现项目归属全是空的。

    `chain` / `track` 在契约 1.7 已转遗留字段，仍保留注解（标注 deprecated）。
    """
    spec = ingest_contract.build_spec(base_url="http://x")
    fields = {field["name"]: field for field in spec["models"]["event"]}

    for name in ("project_id", "confidence", "chain", "track"):
        note = (fields[name].get("note") or "") + (fields[name].get("owner") or "")
        assert "采集侧" in note, f"{name} 的注解必须说明它由采集侧负责（否则会被误以为工作台会算）"

    # 遗留字段必须明确标为「受理但忽略」
    for name in ("chain", "track"):
        note = fields[name].get("note") or ""
        assert "遗留" in note or "废弃" in note, f"{name} 必须标注为遗留字段"
        assert "忽略" in note, f"{name} 必须说明「受理但忽略」"


# ============================================================
# 三、枚举与 enums 一致（防漂移的第三条防线）
# ============================================================


def test_event_type_enum_matches_source() -> None:
    """事件类型取值必须与 `app.enums.EventType` 一致。

    加一类事件类型时若忘了同步契约说明，Agent 读到的是**旧的**取值表，
    于是它永远不会给出新类型 —— 功能上线了但没人用得上。
    """
    spec = ingest_contract.build_spec(base_url="http://x")
    described = set(spec["enums"]["event_type"]["values"])
    actual = {member.value for member in EventType}
    assert described == actual, f"event_type 不一致：只在说明里 {described - actual}，只在枚举里 {actual - described}"


def test_opportunity_types_are_a_subset_of_event_types() -> None:
    """「机会类」必须是事件类型的子集 —— 标错了会让高价值判定失真。"""
    spec = ingest_contract.build_spec(base_url="http://x")
    opportunity = set(spec["enums"]["event_type"]["opportunity_values"])
    all_types = set(spec["enums"]["event_type"]["values"])
    assert opportunity <= all_types, f"机会类里出现了非事件类型：{opportunity - all_types}"

    # 与 enums 里的实际定义对齐（高价值判定依赖它）
    from app.enums import OPPORTUNITY_EVENT_TYPES

    assert opportunity == {item.value for item in OPPORTUNITY_EVENT_TYPES}


@pytest.mark.parametrize(
    ("key", "enum_cls"),
    [
        ("confidence", Confidence),
        ("source_group", SourceGroup),
    ],
)
def test_other_enums_match_source(key: str, enum_cls) -> None:
    spec = ingest_contract.build_spec(base_url="http://x")
    described = set(spec["enums"][key]["values"])
    actual = {member.value for member in enum_cls}
    assert described == actual, f"{key} 不一致"


def test_downgrade_targets_match_documented_behavior() -> None:
    """降级目标必须与实际降级逻辑一致。

    `event_type` → `other`、`confidence` → `none` 是写在 m4 §4.2 的硬规则。
    若说明里写了一个与实现不同的降级目标，对接方会按错的目标做兼容。
    """
    spec = ingest_contract.build_spec(base_url="http://x")
    assert spec["enums"]["event_type"]["degrade_to"] == EventType.OTHER.value
    assert spec["enums"]["confidence"]["degrade_to"] == Confidence.NONE.value
    # source_group 刻意不降级（只用于分组计数）
    assert spec["enums"]["source_group"]["degrade_to"] is None
    # 批次状态未知值降级为 partial（终态，不阻塞后续采集）
    assert spec["enums"]["run_status"]["degrade_to"] == IngestStatus.PARTIAL.value


# ============================================================
# 四、版本协商
# ============================================================


def test_same_major_is_accepted() -> None:
    ok, message = ingest_contract.check_version("1.0")
    assert ok is True, "次版本差异应被受理（向后兼容）"
    assert message, "次版本差异应给出提示，便于发现版本不一致"


def test_contract_version_is_1_7() -> None:
    """契约版本为 1.7（ADR-010）：`track`/`chain` 转 deprecated，向后兼容。"""
    assert ingest_contract.CONTRACT_VERSION == "1.7"
    # 旧采集器提交 1.6 仍受理（仅 warning）
    ok, message = ingest_contract.check_version("1.6")
    assert ok is True
    assert message and "向后兼容" in message


def test_schema_version_defaults_match_contract_version() -> None:
    """schema 的 `contract_version` 默认值必须 == `CONTRACT_VERSION`（防漂移）。

    这条守的是一个**静默**的退化：默认值曾在 `schemas/ingest.py` 与
    `services/ingest_contract.py` 各写一遍字面量，升版本时改了一处、漏了另一处
    不会报错 —— 采集侧拿到的协商版本就与工作台自称的不一致。
    现三处引用 `app/enums.py` 的同一常量，本测试把「同源」钉死。
    """
    assert IngestEventsIn.model_fields["contract_version"].default == (
        ingest_contract.CONTRACT_VERSION
    )
    assert IngestProjectsIn.model_fields["contract_version"].default == (
        ingest_contract.CONTRACT_VERSION
    )
    assert ingest_contract.CONTRACT_VERSION == "1.7", "取值不得漂移"


def test_exact_version_has_no_warning() -> None:
    ok, message = ingest_contract.check_version(ingest_contract.CONTRACT_VERSION)
    assert ok is True
    assert message is None, "版本完全一致时不该有提示"


def test_different_major_is_rejected() -> None:
    """主版本不同必须拒绝 —— 那意味着破坏性改动。"""
    ok, message = ingest_contract.check_version("2.0")
    assert ok is False
    assert "主版本" in (message or "")


@pytest.mark.parametrize("bad", ["", "abc", "v1", "一", "1.x"])
def test_unparsable_version_is_rejected(bad: str) -> None:
    """版本号解析不出来必须拒绝，不能默认放行 —— 默认放行等于放弃版本协商。"""
    ok, _ = ingest_contract.check_version(bad)
    assert ok is False, f"{bad!r} 不该被接受"


def test_version_check_is_used_by_endpoints() -> None:
    """契约协商必须**真的被路由调用**。

    这条守的是一个很容易复发的退化：`contract_version` 曾经在三个模型上
    声明了默认值、却没有任何地方读取 —— 是个**死字段**，
    两侧版本不一致完全无法发现。加了这个函数之后，
    若哪天有人把调用删掉，这里会变红。
    """
    import pathlib

    routers = pathlib.Path(__file__).resolve().parents[1] / "app" / "routers"
    ingest_src = (routers / "ingest.py").read_text(encoding="utf-8")
    tasks_src = (routers / "tasks.py").read_text(encoding="utf-8")

    assert "_accept_contract(payload.contract_version)" in ingest_src, (
        "采集写入接口没有做契约版本协商 —— contract_version 又变回死字段了"
    )
    assert "_accept_contract(payload.contract_version)" in tasks_src, (
        "任务回传接口没有做契约版本协商"
    )


# ============================================================
# 五、交给 Agent 的提示词
# ============================================================
#
# 这一组守的是本轮最重要的一条约束：**工作台不规定"采集什么"**。
#
# 背景：原先这里有**两段**提示词，且都塞进了具体采集目标
# （"搜索 <片区> 的近期动态，关注采购/招标/开工/签约…"）。两个问题：
#
#   ① 工作台无权预设采集范围 —— 采哪些片区、关注哪些信息、盯哪些客户，
#      是**使用方与 Agent 对话时要确认的事**；
#   ② "怎么交付"（契约）与"交付什么"混在一起，导致提示词无法通用。
#
# 现在只有**一段**：只讲契约，并把"采集什么"交还给对话（第一步就是先问用户）。
# ============================================================

#: 区域特定的词 —— 出现在契约或提示词里，就说明工作台又开始规定区域了。
#:
#: 加这个守卫是因为"顺手写个示例"极容易把真实地名带进去 —— 本轮就真实发生了**三次**
#: （提示词里的搜索角度、示例 JSON 里的 street_scope 与链/赛道、模型字段的 description）。
#: 每一处单独看都"只是个例子"，合起来就是一份区域预设；而它是**静默的** ——
#: 不报错、不失败，只是换个片区就全错。
#:
#: 开源版仓库**不含**真实区域词（脱敏）。防线由本机本地词表提供：
#: 若同目录存在 `region_specific_words.local.txt`，读取其中的非空行作为词表；
#: 不存在则为空列表（此时断言自然通过）。真实词表只存在于本机、已被 .gitignore 忽略，
#: 因此既能守住本机的契约不被区域化，又不会把真实地名带进开源仓库。
_LOCAL_WORDS_FILE = Path(__file__).with_name("region_specific_words.local.txt")
if _LOCAL_WORDS_FILE.exists():
    _REGION_SPECIFIC_WORDS = [
        line.strip()
        for line in _LOCAL_WORDS_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
else:
    _REGION_SPECIFIC_WORDS: list[str] = []


def _prompt(base_url: str = "http://192.0.2.10:8000") -> str:
    return ingest_contract.build_spec(base_url=base_url)["agent_prompt"]


def test_prompt_is_single_and_substantial() -> None:
    """只有**一段**提示词，且足够自足。

    从"两段"收敛成"一段"是刻意的：两段并列等于把"我该走哪条路"的选择
    推给使用者，而使用者此时并不知道该怎么选。一段通用提示词里直接写明
    "按情况选一条路径"，由 Agent 判断。
    """
    spec = ingest_contract.build_spec(base_url="http://x")
    assert isinstance(spec["agent_prompt"], str), "agent_prompt 应当是一段文本，不是字典"
    assert len(spec["agent_prompt"]) > 800, "提示词太短，不足以让 Agent 独立完成工作"


def test_prompt_tells_agent_to_confirm_scope_with_user_first() -> None:
    """**提示词必须把"采集什么"交还给对话**（本轮的核心）。

    这是最容易被"优化"掉的一条：提示词看起来越具体越好用，
    于是很容易有人把采集范围直接写进去。但那样工作台就替使用方做了决定 ——
    换个片区、换个关注点就全错，而使用者甚至不会意识到"这里本来可以改"。
    """
    prompt = _prompt()
    assert "跟用户确认" in prompt, "提示词必须要求 Agent 先跟用户确认采集范围 —— 工作台无权预设"
    assert "不要自己假定" in prompt or "不要假定" in prompt, (
        "提示词必须明确禁止 Agent 自行假定采集范围"
    )


def test_prompt_covers_both_starting_points() -> None:
    """提示词要覆盖两种真实起点：从零实现 / 已有数据按契约改造。

    只写"从零实现"的话，已经有采集器或现成数据的用户会以为无从下手 ——
    而"按契约改造数据"恰恰是更省事的那条路。
    """
    prompt = _prompt()
    assert "还没有采集器" in prompt or "从零实现" in prompt, "缺「从零实现」这条路径"
    assert "已有采集器" in prompt or "现成数据" in prompt, "缺「已有数据接入」这条路径"
    assert "改造" in prompt, "应明确提到「按契约改造数据格式」"


def test_prompt_lets_agent_decide_how_to_collect() -> None:
    """采集方式由 Agent 决定（脚本抓 / 搜索补充 / 两者结合），工作台不规定。

    原先的提示词分两段，隐含地规定了"脚本抓这一步用 A、宽搜用 B"。
    合并后要明确：**实现方式不限，契约是唯一约束**。
    """
    prompt = _prompt()
    assert "由你决定" in prompt or "实现方式不限" in prompt, (
        "提示词应说明实现方式由 Agent 决定，契约是唯一约束"
    )


def test_prompt_carries_the_http_contract() -> None:
    """提示词必须给出完整契约：三步接口、认证、字段、枚举、纪律。

    三步接口一个都不能少，尤其 `finish` —— 漏掉它会让批次永远停在 running，
    从而挡住后续所有采集（工作台只允许一个批次在跑）。
    """
    prompt = _prompt()

    assert "192.0.2.10:8000" in prompt, "必须含**配置好的**工作台地址"
    for path in ("/api/ingest/runs", "/api/ingest/events"):
        assert path in prompt, f"提示词缺少接口 {path}"
    assert "finish" in prompt, "提示词必须提到 finish —— 漏调会让批次卡在 running"
    assert "INGEST_TOKEN" in prompt, "必须说明认证方式"

    # 字段与枚举要能让 Agent 直接照着实现
    for field in ("title", "event_date", "source", "source_group", "event_type", "confidence"):
        assert field in prompt, f"提示词缺少必填字段 {field}"
    assert "procurement" in prompt and "construction" in prompt, "提示词缺少枚举取值"

    # 纪律
    assert "绝不编造" in prompt, "必须带上「绝不编造」这条最高纪律"
    assert "终态" in prompt, "必须说明批次要落终态"


def test_prompt_states_which_judgements_are_theirs() -> None:
    """提示词必须点明"哪些判断由 Agent 自己做" —— 这是最容易误解的地方。

    契约里有 `project_id` / `confidence` 这些字段，Agent 很容易以为
    "工作台会帮我填"。那会导致提交上来的数据项目归属全空、置信度全 none，
    而看板的高价值区一片空白 —— 且没有任何报错。
    """
    prompt = _prompt()
    for field in ("project_id", "confidence", "is_noise"):
        assert field in prompt, f"提示词应点名 {field} 由 Agent 负责"
    assert "必须你自己完成" in prompt or "必须你自己做" in prompt, (
        "提示词必须明确区分「哪些工作台不替你做」"
    )
    # 事件板块由工作台按命中项目继承，提示词必须讲清这一点（不再由 track 推导）
    assert "板块" in prompt and ("继承" in prompt or "工作台" in prompt), (
        "提示词应说明事件板块由工作台按命中项目继承，采集侧不用填"
    )


def test_prompt_does_not_hardcode_localhost_when_configured() -> None:
    """配了对外地址时，提示词里不该再出现 localhost —— 那会把采集器指向它自己。

    真实场景：工作台部署在 NAS，你在浏览器用 `localhost` 打开看板，
    复制走的提示词里就会是 `http://localhost:8000` —— 而 Agent 在**另一台机器**上，
    那个地址是它自己。症状是"连不上"，很容易被误判成"工作台没起来"。
    """
    prompt = _prompt("http://10.0.0.5:9000")
    assert "127.0.0.1" not in prompt
    assert "localhost" not in prompt


def test_contract_prescribes_nothing_regional() -> None:
    """**整个契约里不得出现区域特定内容**（本轮核心约束的回归守卫）。

    契约会被 Agent 读到并模仿。一旦里面出现真实地名，Agent 就会照着填 ——
    换个片区全错，而工作台本不该对"采哪个片区"有任何主张。

    这条守卫不是假想：本轮修这个时，真实地名散落在三个地方，
    而每一处单独看都"只是个例子"。
    """
    import json

    spec = ingest_contract.build_spec(base_url="http://x")
    text = json.dumps(spec, ensure_ascii=False)

    found = [word for word in _REGION_SPECIFIC_WORDS if word in text]
    assert not found, (
        f"契约里出现了区域特定内容：{found}。\n"
        "契约应当对任何片区通用 —— 采集范围由使用方与 Agent 对话决定，"
        "工作台不预设（ADR-008）。请改为中性表述或明显的占位符。"
    )


def test_street_scope_is_not_prescribed_by_workbench() -> None:
    """`street_scope` 必须标为"取值由采集侧决定"，而不是列一份工作台规定的取值表。

    这个字段原先取一个街道枚举（含具体街道名）—— 但工作台
    自己**不用它做任何业务逻辑**，字段类型是自由 `str`、不做校验。
    该枚举已随区域脱敏删除，字段仍为自由 `str`。
    既然不校验也不使用，列出一份具体取值就只是误导（还隐含了区域假设）。
    """
    spec = ingest_contract.build_spec(base_url="http://x")
    item = spec["enums"]["street_scope"]

    assert item["values"] is None, "street_scope 不该由工作台列出取值"
    assert item.get("free_text") is True, "应标为自由文本"
    assert "采集侧" in item["note"], "说明里要点明取值由采集侧决定"


def test_contract_discloses_no_implementation_details() -> None:
    """契约里不得出现某个**具体实现**的内部细节。

    原先示例 JSON 里带着 `raw_data.list_id: "agent_contribution"` ——
    那是某个采集器实现的内部标识，不是契约的一部分。照着抄会让人以为必须传它。
    契约只管"交付格式"，不管"你怎么实现"。
    """
    import json

    spec = ingest_contract.build_spec(base_url="http://x")
    text = json.dumps(spec, ensure_ascii=False)

    for word in ("agent_contribution", "pipeline.src", "playwright"):
        assert word not in text, (
            f"契约里出现了实现细节 {word!r} —— 契约只定义交付格式，实现方式由采集方自由决定"
        )


# ============================================================
# 六、引用必须"对方够得到"（用户发现的问题）
# ============================================================
#
# 提示词原先结尾写的是仓库里的文件路径：
#     `<仓库根目录>/docs/COLLECTOR-CONTRACT.md`
# 这句话在**四种真实场景**下都不成立：
#   1. 同机开发 —— `<仓库根目录>` 是字面占位符，不是真路径，Agent 不知道去哪找
#   2. 容器部署 —— 镜像只 COPY backend/，docs/ 根本不在里面
#   3. 采集器单独搬走 —— docs/ 不在 pipeline/ 目录下
#   4. Agent 在另一台机器 —— 够不到
#
# 根因：引用了一个"对方不保证能访问"的东西。而**工作台自身的地址是唯一保证
# 可达的**（Agent 的任务就是往它 POST 数据）。所以改为经 HTTP 提供。
# 下面这组测试把"引用必须可达"钉住。
# ============================================================


def test_prompt_references_http_not_a_filesystem_path() -> None:
    """提示词里的引用必须是 **HTTP 地址**，不能是文件路径。

    这条是本组最重要的一条。文件路径看起来"更直接"，所以很容易有人改回去 ——
    而它在容器/跨机/采集器单独部署时全都失效，且**失效是静默的**：
    提示词照样能被复制、Agent 照样会去"找"，只是找不到。
    """
    prompt = _prompt("http://10.0.0.5:9000")

    # 必须给出可访问的 HTTP 引用
    assert "http://10.0.0.5:9000/api/ingest/contract" in prompt, (
        "提示词必须给出完整规范的 HTTP 地址（用同一个 INGEST 令牌即可取）"
    )

    # 不得出现文件路径式的引用
    for bad in (".md", "docs/", "<仓库根目录>", "仓库根"):
        assert bad not in prompt, (
            f"提示词里出现了文件路径式引用 {bad!r} —— 它在容器部署（镜像不含 docs/）、"
            "采集器单独搬走、Agent 跨机时都不成立。改为经 HTTP 提供"
        )


def test_spec_docs_field_gives_http_urls() -> None:
    """`docs` 字段也必须是 HTTP 地址 —— 它在界面上是给人看的，路径对人同样无意义。"""
    spec = ingest_contract.build_spec(base_url="http://10.0.0.5:9000")
    docs = spec["docs"]

    assert docs["contract"].startswith("http://10.0.0.5:9000/"), "契约规范应给 HTTP 地址"
    assert docs["contract"].endswith(ingest_contract.CONTRACT_DOC_ROUTE)
    # 人类会话没有 INGEST 令牌，所以另给一个会话可达的地址
    assert docs["contract_human"].endswith("/api/monitor/contract.md")

    for value in docs.values():
        assert not value.startswith("<"), f"文档引用里不该有占位符：{value}"


def test_contract_doc_is_locatable() -> None:
    """完整规范文档必须能被后端找到（否则那条 HTTP 引用指向 503）。"""
    path = ingest_contract.resolve_contract_doc_path()
    assert path is not None, (
        "找不到 docs/COLLECTOR-CONTRACT.md —— 提示词会引用一个返回 503 的地址。\n"
        "容器部署时请确认镜像包含该文件（deploy/Dockerfile 有 COPY docs/，"
        "且 .dockerignore 放行了它）"
    )
    assert path.is_file()
    assert path.stat().st_size > 1000, "文档内容过短，可能被截断或放错了文件"


def test_contract_doc_content_is_usable_by_an_agent() -> None:
    """文档内容要真的够用：含三步接口、字段表、错误码、可运行示例。

    只断言"文件存在"是不够的 —— 一个空壳文件也能通过。这里检查它包含
    Agent 实际需要的四类内容，否则"完整规范"只是名义上的。
    """
    doc = ingest_contract.read_contract_doc()

    for section in ("/api/ingest/runs", "/api/ingest/events", "finish"):
        assert section in doc, f"规范里缺少接口说明：{section}"
    for field in ("title", "event_date", "source_group", "confidence", "is_noise"):
        assert field in doc, f"规范里缺少字段说明：{field}"
    assert "401" in doc and "403" in doc, "规范里缺少错误码说明"
    assert "import urllib" in doc or "urllib.request" in doc, "规范里缺少可运行示例"


def test_dockerfile_copies_the_contract_doc() -> None:
    """容器镜像必须包含契约文档 —— 否则那条 HTTP 引用在容器部署下直接 503。

    ⚠️ **本机没有 Docker，这条是静态断言而非构建实测**。
    但它能挡住最容易发生的回归：有人清理 Dockerfile 时把那行 COPY 当"多余的文档拷贝"删掉。
    """
    import pathlib

    dockerfile = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")

    assert "COPY docs/" in text, (
        "Dockerfile 没有 COPY docs/ —— 镜像里不会有 COLLECTOR-CONTRACT.md，"
        "`GET /api/ingest/contract` 会返回 503"
    )


# ============================================================
# 七、`build_spec` 的输出必须能被响应模型承载
# ============================================================


def test_every_spec_key_is_declared_in_the_response_model() -> None:
    """`build_spec()` 产出的每个键，`IngestContractOut` 都必须声明。

    ## 为什么这条测试必须存在

    Pydantic 的响应模型会**静默丢弃未声明的字段**。所以"在 `build_spec` 里加了数据、
    忘了在 schema 里声明"的后果是：接口照常返回 200、字段却不翼而飞，
    前端拿不到、没有任何报错、日志里也没有痕迹。

    这不是假想 —— 本轮加 `matching`（匹配指引）时就真实踩到了：
    `build_spec` 里加了键、schema 忘了声明，接口返回的契约里**就是没有那一段**，
    而我是对比响应时才发现的。

    > 这条守的是"两边同步"，与字段表那条（从模型生成，防漏）方向相反 ——
    > 那条防"模型有、说明漏"，这条防"说明有、模型漏"。
    """
    from app.schemas.monitor import IngestContractOut

    spec = ingest_contract.build_spec(base_url="http://x")
    declared = set(IngestContractOut.model_fields.keys())
    provided = set(spec.keys())

    missing = provided - declared
    assert not missing, (
        f"`build_spec` 提供了响应模型未声明的键：{sorted(missing)}。\n"
        "Pydantic 会把它们**静默丢掉** —— 接口照常 200，但字段不翼而飞。\n"
        "请在 `app/schemas/monitor.py` 的 `IngestContractOut` 里补声明。"
    )


def test_matching_guide_survives_the_response_model() -> None:
    """匹配指引必须真的出现在响应里（`matching` 那段）。

    单独钉一条，因为它是本轮修的核心缺口：不给项目池地址与匹配方法，
    采集侧就没法做匹配 —— 而那正是"127 条只匹配上 6 条"的直接原因。
    """
    from app.schemas.monitor import IngestContractOut

    spec = ingest_contract.build_spec(base_url="http://x")
    payload = IngestContractOut(**spec).model_dump()

    matching = payload.get("matching")
    assert matching is not None, "契约响应里没有 matching —— 采集侧拿不到匹配指引"
    assert matching["projects_endpoint"] == ingest_contract.PROJECTS_ROUTE
    assert matching["method"], "匹配方法不能是空的"
    assert matching["confidence_levels"], "必须说明 strong / candidate / none 的含义"


def test_prompt_tells_agent_to_fetch_projects_first() -> None:
    """提示词必须明确「先拉项目池」—— 那是匹配的基准。

    Agent 不会自己想到"工作台还有个项目池接口"；不写进提示词，
    它就只能靠猜或靠碰巧能访问到的文件（实测：注册了项目、只匹配上 6 条，
    但那是运气 —— 它在同机能读到仓库里的 profile）。
    """
    prompt = _prompt()

    assert ingest_contract.PROJECTS_ROUTE in prompt, "提示词必须给出项目池的地址"
    assert "项目池" in prompt, "提示词必须说明要取项目池"
    # 匹配方法要能落地（否则 Agent 仍不知道 strong 与 candidate 的分界）
    assert "别名" in prompt and "锚点" in prompt, "提示词应说明用什么信号做匹配"
    assert "strong" in prompt and "candidate" in prompt, "提示词应给出置信度的判据"

    # 也必须讲清"不要填板块"（事件板块由工作台按命中项目继承，契约里没有这个字段）
    assert "板块" in prompt and ("不用管" in prompt or "工作台" in prompt), (
        "提示词应说明事件板块由工作台按命中项目继承，采集侧不用填"
    )

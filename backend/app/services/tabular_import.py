"""表格导入的通用骨架（生产导入通道共用）。

`customer_import` 与 `org_import` 面对的是同一类问题：读一份仓库外的表格、
把列名对到内部字段、逐行校验、给一份可读的报告、默认不写库。差异只在
「有哪些字段」与「怎么写库」。

这里放**与业务无关**的那部分：文件读取、列映射、问题行、报告渲染。
不抽出来的话，两个通道会各有一份读取逻辑与报告渲染 ——
于是"GBK 能不能读""空行算不算问题"这类判断会各自漂移。

## 两条贯穿性约定

1. **缺省不写库**。`ImportReport.applied` 为 False 时不允许有任何写入。
   生产导入不可逆，"忘了加参数"只该得到一份报告。
2. **问题分两类**：`skipped=True` 是"整行没导入"（必须修），
   `skipped=False` 是"行进来了但某字段按保守值处理"（可接受）。
   报告必须分开列，否则"跳过 3 条"与"问题 4 条"并列会让人发懵。
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field as dataclass_field
from datetime import date, datetime
from pathlib import Path

#: 单文件行数上限 —— 防御性护栏。真实的名单/清单都是几百行，
#: 十万行一定是给错了文件（比如把数据库导出当成了名单）。
MAX_ROWS = 100_000


def normalize_header(name: str) -> str:
    """列名归一：去空白、去下划线、转小写、全角括号转半角、去全角空格。

    真实导出常见「客户名称（全称）」这类带括号的列名，去掉括号内容会误伤，
    故只做形态归一，不做语义截断。
    """
    text = (name or "").strip().lower()
    text = text.replace("_", "").replace(" ", "").replace("\u3000", "")
    return text.replace("（", "(").replace("）", ")")


def normalize_cell(value: str) -> str:
    """单元格值归一：去首尾空白（含全角空格与零宽字符）与首尾引号。"""
    return (value or "").strip().strip("\"'").replace("\u3000", " ").strip()


# ============================================================
# 读取（csv / xlsx）
# ============================================================


def decode_csv_bytes(data: bytes, *, filename: str = "") -> str:
    """把 CSV 字节解码成文本：先 `utf-8-sig`（剥 BOM），失败再回落 `gbk`。

    中文 Windows 版 Excel 另存的「CSV」默认就是 **GBK**。以前调用方图省事用
    `errors="replace"`，会把 GBK 静默解成 U+FFFD —— 中文名全乱**且不报错**，
    乱码直接入库。这里改为显式回落：两种编码都失败才抛 `ValueError`
    （不静默），调用方按上下文补可读提示。所有 CSV 入口共用本函数，
    避免"GBK 能不能读"的判断在几处各自漂移。

    `filename` 仅用于错误信息里定位文件。
    """
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    label = f"：{filename}" if filename else ""
    raise ValueError(f"无法解码 CSV{label}（已尝试 UTF-8 与 GBK）")


def _read_csv(path: Path) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """读 CSV（编码回落统一走 `decode_csv_bytes`：UTF-8-sig → GBK）。"""
    text = decode_csv_bytes(path.read_bytes(), filename=path.name)
    rows = list(csv.reader(io.StringIO(text, newline="")))

    if not rows:
        return [], []
    # 行号按 Excel 计（表头是第 1 行，数据从第 2 行起）——
    # 用户是拿着 Excel 在改，行号必须能直接对上
    return rows[0], [(index + 2, row) for index, row in enumerate(rows[1:])]


def _read_xlsx_stream(stream) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """读 xlsx 工作簿（文件对象或路径皆可），返回 `(表头, [(Excel 行号, 单元格)])`。

    只用**第一个工作表**（真实导出约定俗成第一张就是数据）。单元格统一转成
    文本：`None → ""`、其余 `str(...).strip()`。日期单元格（openpyxl 借
    `data_only=True` 返回 `datetime`）会得到 `"2024-03-15 00:00:00"` —— 宽松
    日期解析（`parse_loose_date`）能识别带时间的 ISO 串，故这里无需特判。
    """
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - 取决于部署环境
        raise RuntimeError(
            "读取 .xlsx 需要 openpyxl。请任选其一：\n"
            "  1) pip install openpyxl\n"
            "  2) 在 Excel 里另存为 CSV（UTF-8）后改用 .csv 导入"
        ) from exc

    workbook = load_workbook(stream, read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]
        header: list[str] = []
        data: list[tuple[int, list[str]]] = []
        for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            cells = ["" if cell is None else str(cell).strip() for cell in row]
            if row_index == 1:
                header = cells
                continue
            if not any(cells):
                # 整行空白（Excel 末尾常见）。这里顺手跳过是**内存优化**，
                # 真正的语义判断在 `build_rows`，两条读取路径共用那一处
                continue
            data.append((row_index, cells))
            if len(data) > MAX_ROWS:
                raise ValueError(f"数据行数超过 {MAX_ROWS}，请确认导入的是名单/清单")
        return header, data
    finally:
        workbook.close()


def _read_xlsx(path: Path) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """读磁盘上的 xlsx（需要 openpyxl）。"""
    with path.open("rb") as handle:
        return _read_xlsx_stream(handle)


def read_xlsx_bytes(data: bytes) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """从内存字节读 xlsx（HTTP multipart 上传通道用，不落盘）。

    与 `_read_xlsx` 共用同一解析核心，故两条入口的单元格语义完全一致。
    """
    return _read_xlsx_stream(io.BytesIO(data))


def read_rows(path: Path) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """读表格，返回 `(表头, [(Excel 行号, 单元格列表)])`。"""
    if not path.exists():
        raise FileNotFoundError(f"找不到文件：{path}")
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _read_xlsx(path)
    if suffix in (".csv", ".txt"):
        return _read_csv(path)
    raise ValueError(f"不支持的文件类型：{suffix}（支持 .xlsx / .xlsm / .csv）")


def looks_like_xlsx(data: bytes) -> bool:
    """内容嗅探：xlsx/xlsm 本质是 zip，开头必是 `PK\\x03\\x04`。

    上传文件常被浏览器/代理丢掉扩展名，只认后缀会把 xlsx 当 CSV 去解码，
    用户看到的是"编码错误"。后缀与内容任一命中即按 xlsx 处理。
    """
    return data[:4] == b"PK\x03\x04"


#: 宽松日期的中文写法：`YYYY年M月D日`（日字可省）。
_CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
#: 宽松日期的分隔符写法：`YYYY-M-D` / `YYYY/M/D` / `YYYY.M.D`（月日可一位）。
_SEP_DATE_RE = re.compile(r"(\d{4})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})")
#: 紧凑写法：`YYYYMMDD`（恰好八位数字）。
_COMPACT_DATE_RE = re.compile(r"(\d{4})(\d{2})(\d{2})")


def parse_loose_date(value: object) -> date:
    """宽松日期解析 —— 只认**无歧义**的写法，解析不出即抛 `ValueError`。

    支持（大小写/空白不敏感）：

    - ISO 及带时间：`2024-03-15`、`2024-03-15 00:00:00`、`2024-03-15T00:00:00`
      （Excel 日期单元格经 `str()` 后就是第一种带 ` 00:00:00` 的形态）；
    - 分隔符：`2024/3/15`、`2024.3.15`、`2024-3-15`；
    - 中文：`2024年3月15日`、`2024年3月15`；
    - 紧凑：`20240315`；
    - `datetime` / `date` 对象（Excel 日期单元格直接传入时）。

    **刻意拒绝**缺年份（`3/15`）、月在前（`15/3/2024`）等写法：源数据里这类
    写法无法判断是月/日还是日/月，猜一个就会有合同挂到错误到期日、进错提醒
    窗口，且错过一次提醒很难被发现。宁可该行失败让用户修数据。

    失败时抛 `ValueError("格式无法识别，收到「…」")`，调用方按字段补前缀
    （如"到期日格式无法识别，收到「…」"）。
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = ("" if value is None else str(value)).strip()
    if not text:
        raise ValueError("格式无法识别，收到空值")

    # 去掉时间部分：日期列若被存成 datetime，字符串形如 "2024-03-15 00:00:00"。
    text = re.split(r"[ T]", text, maxsplit=1)[0]

    match = _CN_DATE_RE.fullmatch(text)
    if match is None:
        match = _SEP_DATE_RE.fullmatch(text)
    if match is not None:
        year, month, day = match.groups()
    else:
        compact = _COMPACT_DATE_RE.fullmatch(text)
        if compact is None:
            raise ValueError(f"格式无法识别，收到「{text}」")
        year, month, day = compact.groups()

    try:
        return date(int(year), int(month), int(day))
    except ValueError as exc:  # 月份/日越界等
        raise ValueError(f"格式无法识别，收到「{text}」") from exc


def hash_file(path: Path) -> str:
    """文件 SHA-256。进审计，用于回答"这份数据是哪来的、有没有换过"。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ============================================================
# 列映射
# ============================================================


def resolve_mapping(
    header: list[str],
    aliases: dict[str, tuple[str, ...]],
    overrides: dict[str, str] | None = None,
) -> tuple[dict[str, int], list[str]]:
    """把表头解析成 `{目标字段: 列下标}`。

    返回 `(mapping, unrecognized_columns)`。**未识别的列不报错** ——
    真实导出常带「是否有效」「更新日期」这类系统不关心的列，
    为此中止导入毫无道理；但要如实列出来，让用户确认"没被吃掉的列"是预期内的。

    `overrides` 形如 `{"客户全称": "name"}`（**原列名 → 目标字段**），
    优先级高于自动识别 —— 列名变了、或自动识别认错了
    （如同时存在「客户名称」与「客户全称」两列），用它精确指定。
    """
    overrides = overrides or {}
    normalized = [normalize_header(name) for name in header]

    mapping: dict[str, int] = {}
    used: set[int] = set()

    # ① 显式覆盖优先
    for column_name, target in overrides.items():
        if target not in aliases:
            raise ValueError(
                f"--map 的目标字段「{target}」不存在。可选：{'、'.join(sorted(aliases))}"
            )
        key = normalize_header(column_name)
        if key not in normalized:
            raise ValueError(f"--map 指定的列「{column_name}」不在表头中")
        index = normalized.index(key)
        mapping[target] = index
        used.add(index)

    # ② 自动识别（按别名表声明顺序，先到先得，避免一列被两个字段抢）
    for target, names in aliases.items():
        if target in mapping:
            continue
        candidates = {normalize_header(name) for name in names}
        for index, name in enumerate(normalized):
            if index in used:
                continue
            if name in candidates:
                mapping[target] = index
                used.add(index)
                break

    unrecognized = [
        header[index]
        for index in range(len(header))
        if index not in used and (header[index] or "").strip()
    ]
    return mapping, unrecognized


def cell(row: list[str], mapping: dict[str, int], target: str) -> str:
    index = mapping.get(target)
    if index is None or index >= len(row):
        return ""
    return normalize_cell(row[index])


def summarize_row(row: list[str], header: list[str]) -> dict[str, str]:
    """把一行整理成 `{列名: 值}`，仅用于问题报告里的定位。"""
    return {
        (header[index] if index < len(header) else f"col{index}"): (
            row[index] if index < len(row) else ""
        )
        for index in range(min(len(row), len(header)))
    }


def is_blank_row(row: list[str]) -> bool:
    """整行空白。CSV 没有"空行"概念（读出来是一行空字段），xlsx 里也常见于末尾。"""
    return not any((value or "").strip() for value in row)


# ============================================================
# 报告与问题行
# ============================================================


@dataclass
class RowIssue:
    """一行数据的问题。`row_number` 是**Excel 行号**（含表头），便于直接定位。

    ⚠️ 这里的 `field` 属性名与 `dataclasses.field` **同名**，所以模块顶部把它
    `import ... as dataclass_field`。类体内 `field: str | None = None` 会把
    类命名空间里的 `field` 绑定成 `None`，后续 `field(default_factory=...)`
    就会以 `'NoneType' object is not callable` 崩在**导入期** —— 报错还指向
    dataclass 内部，很难一眼看出是命名冲突。
    """

    row_number: int
    message: str
    field: str | None = None
    #: 该行是否被整行跳过。**为 False 表示"这一行仍会导入"** ——
    #: 单个字段看不懂不代表要丢掉整条记录。
    skipped: bool = False
    raw: dict[str, str] = dataclass_field(default_factory=dict)

    def describe(self) -> str:
        where = f"字段 {self.field}" if self.field else "整行"
        return f"第 {self.row_number} 行（{where}）：{self.message}"


@dataclass
class ImportReport:
    """导入报告。dry-run 与实跑共用同一结构 —— 这样"先看报告再决定"是真的等价。

    `subject` 是"导入的是什么"（客户清单 / 成员名单），用于报告标题与审计动作名。
    """

    subject: str = "数据"
    file_path: str = ""
    file_sha256: str = ""
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    applied: bool = False
    mapping: dict[str, int] = dataclass_field(default_factory=dict)
    column_names: dict[str, str] = dataclass_field(default_factory=dict)
    unrecognized_columns: list[str] = dataclass_field(default_factory=list)
    issues: list[RowIssue] = dataclass_field(default_factory=list)
    extra_sections: list[tuple[str, list[str]]] = dataclass_field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return bool(self.issues)

    @property
    def blocking_issues(self) -> list[RowIssue]:
        """导致整行被跳过的问题 —— 必须修，否则这些记录不会进来。"""
        return [item for item in self.issues if item.skipped]

    @property
    def field_warnings(self) -> list[RowIssue]:
        """字段级提醒 —— 行照常导入，只有该字段按保守值处理。"""
        return [item for item in self.issues if not item.skipped]

    def render(self) -> str:
        """人类可读报告。CLI 直接打印它。

        ⚠️ 这是**终端输出**，不要用 Markdown 强调（`**粗体**` 会原样显示星号）。
        """
        mode = "已写入" if self.applied else "试运行（未写入任何数据）"
        lines = [
            f"=== {self.subject}导入 · {mode} ===",
            f"文件：{self.file_path}",
            f"指纹：{self.file_sha256[:16]}…",
            f"数据行：{self.total_rows}",
            "",
            f"新增 {self.created} 条 · 更新 {self.updated} 条 · 无变化 {self.unchanged} 条",
        ]
        if self.skipped:
            lines.append(f"跳过 {self.skipped} 条（见下方「需修正」）")

        lines += ["", "--- 列映射 ---"]
        for target, index in sorted(self.mapping.items(), key=lambda item: item[1]):
            lines.append(f"  {self.column_names.get(target, target):<14} → {target}")
        if self.unrecognized_columns:
            lines.append(f"  未使用（系统不需要）: {'、'.join(self.unrecognized_columns)}")
        else:
            lines.append("  所有列都已被识别")

        for title, body in self.extra_sections:
            lines += ["", f"--- {title} ---", *body]

        blocking = self.blocking_issues
        if blocking:
            lines += ["", f"--- 需修正（{len(blocking)} 条，这些行不会导入）---"]
            for item in blocking[:50]:
                lines.append(f"  {item.describe()}")
            if len(blocking) > 50:
                lines.append(f"  … 另有 {len(blocking) - 50} 条，未全部列出")

        warnings = self.field_warnings
        if warnings:
            lines += [
                "",
                f"--- 提醒（{len(warnings)} 条，行仍会导入，仅该字段按保守值处理）---",
            ]
            for item in warnings[:50]:
                lines.append(f"  {item.describe()}")

        lines += ["", "=" * 40]
        if not self.applied:
            lines.append("这是试运行。确认无误后加 --apply 真正写入。")
        elif blocking:
            lines.append("已完成导入，但有上述行被跳过 —— 修好清单后可重跑（幂等）。")
        else:
            lines.append("导入完成，无问题行。")
        return "\n".join(lines)


def issues_by_row(report: ImportReport) -> list[RowIssue]:
    """按行号升序 —— 用户是拿着 Excel 从上往下改的。"""
    return sorted(report.issues, key=lambda item: item.row_number)

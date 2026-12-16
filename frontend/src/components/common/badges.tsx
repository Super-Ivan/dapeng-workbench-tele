import {
  AlertTriangle,
  Archive,
  Building2,
  CheckCircle,
  CircleEllipsis,
  Coins,
  FileBadge,
  FileText,
  FolderKanban,
  Footprints,
  Handshake,
  HardHat,
  Hourglass,
  Lightbulb,
  PencilLine,
  Radio,
  RefreshCw,
  Star,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import type { CustomerListItem, SectorTag } from "@/api/customers";
import type { SourceKind } from "@/api/opportunities";
import type { FollowUpStatus, Priority } from "@/api/visits";
import {
  CONFIDENCE_LABEL,
  CONTACT_STATUS_LABEL,
  EVENT_TYPE_LABEL,
  FOLLOW_UP_STATUS_LABEL,
  INGEST_STATUS_LABEL,
  OPPORTUNITY_STAGE_LABEL,
  PRIORITY_LABEL,
  SOURCE_STATUS_LABEL,
  daysSinceVisitText,
  isOpportunityEventType,
  isWonStage,
  labelOf,
} from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 提醒级别的视觉分层。
 *
 * 红 → 橙 → 黄三档对应「已超期 / 今日到期 / 即将到期」（m2b §3.2）。
 * 用 Tailwind 默认色阶而非主题令牌：主题里只有 primary/destructive 两个语义色，
 * 而提醒需要**三档可区分**的颜色，硬塞进两个令牌会让「今日到期」和「即将到期」长得一样，
 * 用户就得逐字读文案才能分辨紧迫程度。
 */
export const REMINDER_TONE = {
  overdue: {
    card: "border-destructive/25 bg-destructive/4",
    accent: "text-destructive",
    chip: "border-destructive/25 bg-destructive/10 text-destructive",
    label: "已超期",
  },
  due_today: {
    card: "border-orange-200 bg-orange-50/50",
    accent: "text-orange-700",
    chip: "border-orange-200 bg-orange-100 text-orange-700",
    label: "今日到期",
  },
  due_soon: {
    card: "border-amber-200 bg-amber-50/50",
    accent: "text-amber-700",
    chip: "border-amber-200 bg-amber-100 text-amber-700",
    label: "即将到期",
  },
} as const;

export type ReminderTone = keyof typeof REMINDER_TONE;

// ============================================================
// 客户
// ============================================================

/** 重点客户标记。`source` 决定是否展示「CRM 认定」的附注。 */
export function KeyCustomerBadge({
  isKeyCustomer,
  source,
}: {
  isKeyCustomer: boolean;
  source?: string | null;
}) {
  if (!isKeyCustomer) return <span className="text-muted-foreground">—</span>;
  return (
    <Badge
      variant="outline"
      className="border-amber-300 bg-amber-50 text-amber-800"
      title={source ? `重点客户来源：${labelOf({ crm: "CRM 认定", local: "本地标记", both: "CRM + 本地" }, source)}` : "重点客户"}
    >
      <Star className="size-3 fill-current" />
      重点
    </Badge>
  );
}

/**
 * 板块标签组。
 *
 * 主归属加下划线 + 实心底色，非主归属是空心标签；
 * **软删除的板块置灰并加删除线**而非隐藏 —— 隐藏会让用户以为归属丢了，
 * 而实际上关联仍在（m2a §4.3）。
 */
export function SectorTagList({
  sectors,
  className,
  emptyText = "未归类",
}: {
  sectors: SectorTag[];
  className?: string;
  emptyText?: string;
}) {
  if (sectors.length === 0) {
    return <span className="text-[12.5px] text-muted-foreground">{emptyText}</span>;
  }
  return (
    <span className={cn("inline-flex flex-wrap items-center gap-1", className)}>
      {sectors.map((sector) => (
        <span
          key={sector.sector_id}
          className={cn(
            "inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[12px] leading-none",
            sector.is_active
              ? sector.is_primary
                ? "border-primary/30 bg-secondary font-medium text-secondary-foreground"
                : "border-border text-foreground/75"
              : "border-dashed border-border text-muted-foreground line-through",
          )}
          title={
            sector.is_active
              ? sector.is_primary
                ? `${sector.name}（主归属）`
                : sector.name
              : `${sector.name}（板块已删除）`
          }
        >
          {sector.color && sector.is_active ? (
            <span
              aria-hidden
              className="size-1.5 shrink-0 rounded-full"
              style={{ backgroundColor: sector.color }}
            />
          ) : null}
          {sector.name}
        </span>
      ))}
    </span>
  );
}

/** 联系状态。**中性观察标签** —— 这里绝不出现「超期」二字（m2b §2.5）。 */
export function ContactStatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="text-muted-foreground">—</span>;
  const tone =
    status === "active"
      ? "border-primary/25 bg-secondary text-secondary-foreground"
      : status === "to_contact"
        ? "border-border bg-muted text-muted-foreground"
        : "border-border bg-muted/70 text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(CONTACT_STATUS_LABEL, status)}
    </Badge>
  );
}

/**
 * 「距最近走访」单元格。
 *
 * 两条文案口径在此收口：
 * - `visitOverdue` 为真（重点客户且 >30 天）才允许用红色与「超期」字样；
 * - 没有任何走访记录时标注「建档 N 天」，说明天数是从建档日期推出来的（m2a §5.3）。
 */
export function DaysSinceVisitCell({
  days,
  visitCount,
  visitOverdue,
}: {
  days: number | null;
  visitCount: number;
  visitOverdue: boolean;
}) {
  if (days === null) return <span className="text-muted-foreground">—</span>;

  if (visitOverdue) {
    return (
      <span className="inline-flex items-center gap-1 font-medium text-destructive">
        <AlertTriangle className="size-3" />
        {days} 天
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-1 tabular-nums text-foreground/80">
      {daysSinceVisitText(days, visitCount)}
      {visitCount === 0 ? (
        <span className="text-[11px] text-muted-foreground">（无走访）</span>
      ) : null}
    </span>
  );
}

// ============================================================
// 跟进事项
// ============================================================

export function PriorityBadge({ priority }: { priority: Priority | string }) {
  const tone =
    priority === "high"
      ? "border-destructive/25 bg-destructive/8 text-destructive"
      : priority === "medium"
        ? "border-orange-200 bg-orange-50 text-orange-700"
        : "border-border bg-muted text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(PRIORITY_LABEL, priority)}
    </Badge>
  );
}

export function FollowUpStatusBadge({ status }: { status: FollowUpStatus | string }) {
  const tone =
    status === "completed"
      ? "border-primary/25 bg-secondary text-secondary-foreground"
      : status === "in_progress"
        ? "border-orange-200 bg-orange-50 text-orange-700"
        : status === "closed"
          ? "border-border bg-muted/70 text-muted-foreground line-through"
          : "border-border bg-background text-foreground/80";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(FOLLOW_UP_STATUS_LABEL, status)}
    </Badge>
  );
}

/** 是否处于「已完成/已关闭」—— 终止态不再计入提醒范围。 */
export function isTerminalStatus(status: string): boolean {
  return status === "completed" || status === "closed";
}

/** 便于列表页统一判断某个客户行是否该报警：避免各处重复写 `is_key_customer && days > 30`。 */
export function isVisitOverdue(customer: Pick<CustomerListItem, "visit_overdue">): boolean {
  return customer.visit_overdue;
}

// ============================================================
// 商机
// ============================================================

/**
 * 商机阶段标识。
 *
 * 三档色与阶段分组一一对应（在途 / 已成交 / 已丢单）——
 * 看板上扫一眼就能分辨"还在推"和"已经结束"，不必逐字读阶段名。
 */
export function OpportunityStageBadge({ stage }: { stage: string }) {
  const tone = isWonStage(stage)
    ? "border-primary/30 bg-secondary text-secondary-foreground"
    : stage === "lost"
      ? "border-border bg-muted/70 text-muted-foreground"
      : "border-sky-200 bg-sky-50 text-sky-800";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(OPPORTUNITY_STAGE_LABEL, stage)}
    </Badge>
  );
}

/**
 * 商机卡片的两个标记位：行动超期（红）/ 今日行动（橙）/ 停滞（灰）。
 *
 * 顺序按紧迫程度排，而不是按数据顺序 —— 6 列并排时每张卡片只露出前一个标记，
 * 红的那条必须在最前面。
 */
export function OpportunityAlertBadges({
  actionOverdueDays,
  actionIsToday,
  isStalled,
  stalledDays,
}: {
  actionOverdueDays: number | null;
  actionIsToday: boolean;
  isStalled: boolean;
  stalledDays: number;
}) {
  return (
    <>
      {actionOverdueDays !== null ? (
        <Badge
          variant="outline"
          className="border-destructive/25 bg-destructive/8 text-destructive"
          title="下一步行动日期已过"
        >
          <AlertTriangle className="size-3" />
          超期 {actionOverdueDays} 天
        </Badge>
      ) : actionIsToday ? (
        <Badge variant="outline" className="border-orange-200 bg-orange-50 text-orange-700">
          今日
        </Badge>
      ) : null}

      {isStalled ? (
        <Badge
          variant="outline"
          className="border-border bg-muted text-muted-foreground"
          title={`距上次阶段变更已 ${stalledDays} 天，超过 90 天视为停滞`}
        >
          停滞 {stalledDays} 天
        </Badge>
      ) : null}
    </>
  );
}

/**
 * 金额单元格（单位：万元）。
 *
 * `null` **不显示 0**：金额非必填，把"没填"渲染成 0 会让统计合计看起来自相矛盾。
 * 需要强调缺口时传 `highlightMissing`（统计条与看板列头用）。
 */
export function AmountCell({
  value,
  highlightMissing = false,
  placeholder = "—",
}: {
  value: number | null | undefined;
  highlightMissing?: boolean;
  placeholder?: string;
}) {
  if (value === null || value === undefined) {
    return (
      <span className={cn("text-muted-foreground", highlightMissing && "text-amber-700")}>
        {placeholder}
      </span>
    );
  }
  return (
    <span className="tabular-nums">
      {value}
      <span className="ml-0.5 text-[11px] text-muted-foreground">万</span>
    </span>
  );
}

/** 负责人首字小圆标。看板卡片右下角用它省掉一列宽度（PRD §3.5）。 */
export function ManagerInitialDot({ name }: { name: string | null }) {
  if (!name) {
    return (
      <span className="text-[11px] text-muted-foreground" title="未分配负责人">
        未分配
      </span>
    );
  }
  return (
    <span
      className="inline-flex size-5 shrink-0 items-center justify-center rounded-full bg-secondary text-[11px] font-medium text-secondary-foreground"
      title={name}
    >
      {name.slice(0, 1)}
    </span>
  );
}

/**
 * 来源徽章 —— 商机「从哪来」的**唯一自证**（设计稿 §3.4 R7）。
 *
 * ## 为什么要五档色，而不是一个中性 Badge
 *
 * 晨会过卡点时的第一反应是「这条是谁带来的」：信号是**外部变化**（别人在采购）、
 * 走访是**我方动作**、续约是**存量经营**、项目是**在建关联**。四者的跟进节奏完全不同，
 * 逐字读文案太慢，用色系一眼分开才省事。因此：
 *
 * | kind | 文案 | 语义 | 色系 |
 * |------|------|------|------|
 * | `signal` | 片区动态 | 外部信号（采购/预算/意向…） | 天蓝 |
 * | `renewal` | 续约到期 | 存量合同到期提醒 | 琥珀 |
 * | `visit` | 走访 | 我方走访带出 | 青绿 |
 * | `project` | 项目 | 在建项目关联带出 | 紫罗兰 |
 * | `manual` | 手动 | 人工新建，无来源 | 中性灰 |
 *
 * ## 两个刻意的边界
 *
 * 1. **文案由后端给**（`source_kind_label`）—— 与筛选面板的选项同源，
 *    避免「筛选里写『片区动态』、卡片上写别的」。
 * 2. **来源已归档**（`source_available=false`）时**保留类别**（它是「确实来自事件」
 *    这个事实）、加虚线边框与「来源已归档」标注、**不可点**。不静默降级为「手动」
 *    —— 那会抹掉事实，用户也就无法理解这条商机为何查不到原始信号。
 */
export function SourceKindBadge({
  kind,
  label,
  link,
  available,
  className,
}: {
  kind: SourceKind;
  /** 后端给的徽章文案（`source_kind_label`）。 */
  label: string;
  /** 可跳转路径；`null` 表示无跳转目标（手动 / 来源已归档）。 */
  link: string | null;
  /** 来源实体是否仍存在。false → 标注「来源已归档」。 */
  available: boolean;
  className?: string;
}) {
  const tone = SOURCE_KIND_TONE[kind] ?? SOURCE_KIND_TONE.manual;
  const Icon = SOURCE_KIND_ICON[kind] ?? PencilLine;
  const archived = !available;
  const clickable = Boolean(link) && available;

  const chip = (
    <Badge
      variant="outline"
      className={cn(
        "gap-1",
        archived
          ? "border-dashed border-border bg-muted/60 text-muted-foreground"
          : tone,
        clickable &&
          "cursor-pointer transition-colors hover:border-primary/40 hover:text-primary",
        className,
      )}
      title={
        archived
          ? `来源：${label} —— 来源已归档（原记录已不存在），无法跳转`
          : clickable
            ? `来源：${label} —— 点击回到来源`
            : `来源：${label}`
      }
    >
      <Icon className="size-3 shrink-0" />
      {label}
    </Badge>
  );

  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      {clickable && link ? (
        <Link to={link} className="inline-flex underline-offset-2 hover:underline">
          {chip}
        </Link>
      ) : (
        chip
      )}
      {archived ? (
        <span className="inline-flex items-center gap-0.5 text-[11px] italic text-muted-foreground">
          <Archive className="size-3 shrink-0" />
          来源已归档
        </span>
      ) : null}
    </span>
  );
}

/** 来源档位 → 色系（与提醒三档同一套 Tailwind 默认色阶，不占主题令牌）。 */
const SOURCE_KIND_TONE: Record<SourceKind, string> = {
  signal: "border-sky-200 bg-sky-50 text-sky-800",
  renewal: "border-amber-300 bg-amber-50 text-amber-800",
  visit: "border-emerald-200 bg-emerald-50 text-emerald-700",
  project: "border-violet-200 bg-violet-50 text-violet-700",
  manual: "border-border bg-muted/70 text-muted-foreground",
};

/** 来源档位 → 图标（与片区动态的事件图标语言呼应，但不复用，避免误读为「事件类型」）。 */
const SOURCE_KIND_ICON: Record<SourceKind, LucideIcon> = {
  signal: Radio,
  renewal: RefreshCw,
  visit: Footprints,
  project: FolderKanban,
  manual: PencilLine,
};



// ============================================================
// 片区动态（M4）
// ============================================================

/**
 * 事件类型标签。
 *
 * 机会类用天蓝、背景类用中性灰 —— 分色依据是「业务类别」这一**固定规则**
 * （m4 §2.2 明确不可界面修改）。
 */
export function EventTypeBadge({ eventType }: { eventType: string }) {
  const tone = isOpportunityEventType(eventType)
    ? "border-sky-200 bg-sky-50 text-sky-800"
    : "border-border bg-muted/70 text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(EVENT_TYPE_LABEL, eventType)}
    </Badge>
  );
}

/** 事件类型 → lucide 图标映射（V2.0，卡片极简化用图标代替文字 Badge）。 */
export const EVENT_TYPE_ICON: Record<string, LucideIcon> = {
  intent: Lightbulb,
  procurement: FileText,
  result: CheckCircle,
  budget: Coins,
  signing: Handshake,
  construction: HardHat,
  renewal: RefreshCw,
  policy: FileBadge,
  enterprise: Building2,
  other: CircleEllipsis,
};

/** 事件类型图标。未知类型降级为 CircleEllipsis。 */
export function EventTypeIcon({
  eventType,
  className,
}: {
  eventType: string;
  className?: string;
}) {
  const Icon = EVENT_TYPE_ICON[eventType] ?? CircleEllipsis;
  return <Icon className={className} />;
}

/**
 * 匹配置信度：强命中 / 待核验 / 未匹配。
 *
 * 「待核验」在界面上是**行动提示**（需人工判断是否真机会，m4 §2.4），
 * 所以用橙色而非中性的灰 —— 它不是一种"状态"，而是一个待办。
 */
export function ConfidenceBadge({ confidence }: { confidence: string }) {
  const tone =
    confidence === "strong"
      ? "border-primary/25 bg-secondary text-secondary-foreground"
      : confidence === "candidate"
        ? "border-orange-200 bg-orange-50 text-orange-700"
        : "border-border bg-background text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(CONFIDENCE_LABEL, confidence)}
    </Badge>
  );
}

/** 噪音标记。默认不展示噪音事件；显式勾选后出现，用灰色划线表明"已拦截"。 */
export function NoiseBadge({ isNoise }: { isNoise: boolean }) {
  if (!isNoise) return null;
  return (
    <Badge
      variant="outline"
      className="border-border bg-muted text-muted-foreground"
      title="被采集层拦截的疑似误命中（如外地主体），默认不展示"
    >
      噪音
    </Badge>
  );
}

/**
 * 「Agent 补充」角标 —— 这条来自**宽搜补充**，不是脚本白名单来源。
 *
 * 为什么值得一个专门的角标：脚本只能抓固定的几个政府网站列表页，
 * Agent 能覆盖白名单之外的来源（实测补进过某政府采购网、某交易平台）。
 * 不标出来，用的人看到的就是"和以前一样的一堆动态" —— 既不知道 Agent 干了活，
 * 也就没有动力去用它。**这个角标是 Agent 参与这件事在界面上的唯一凭据。**
 *
 * 用青色系与「高价值」（主色蓝）区分：它表达的是**来源渠道**，不是质量判断。
 */
export function AgentContributedBadge({ isAgentContributed }: { isAgentContributed: boolean }) {
  if (!isAgentContributed) return null;
  return (
    <Badge
      variant="outline"
      className="border-cyan-200 bg-cyan-50 text-cyan-700"
      title="这条由 Agent 宽搜补充 —— 脚本白名单之外的来源，只有搜索才能覆盖到"
    >
      Agent 补充
    </Badge>
  );
}

/** 采集批次状态。 */
export function IngestStatusBadge({ status }: { status: string }) {
  const tone =
    status === "success"
      ? "border-primary/25 bg-secondary text-secondary-foreground"
      : status === "partial"
        ? "border-amber-200 bg-amber-50 text-amber-700"
        : status === "failed"
          ? "border-destructive/25 bg-destructive/8 text-destructive"
          : "border-border bg-background text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(INGEST_STATUS_LABEL, status)}
    </Badge>
  );
}

/** 来源覆盖状态。 */
export function SourceStatusBadge({ status }: { status: string }) {
  const tone =
    status === "ok"
      ? "border-primary/25 bg-secondary text-secondary-foreground"
      : status === "failed"
        ? "border-destructive/25 bg-destructive/8 text-destructive"
        : "border-border bg-muted/70 text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {labelOf(SOURCE_STATUS_LABEL, status)}
    </Badge>
  );
}

/**
 * 项目所属板块单元格 —— ADR-010 下板块是唯一分组轴。
 *
 * **只有两态。** 不变量：**后端保证 `sector_name` 为空 ⟺ `sector_unmapped` 为真**
 * （`services/monitor.py` 的列表与详情两处都是
 * `sector_unmapped = (sector_id is None)`，而 `sector_name` 也只在 `sector_id` 有值时才查表）；
 * 所以「无名字但 unmapped 为假」这一态不可达，不留死分支 —— 该分支的存在反而会掩盖
 * 后端若真的违反了这条不变量（比如出现悬空 `sector_id`），那时应当去修数据而不是靠前端兜文案。
 *
 * - `sector_name` 有值 → 正常显示板块名；
 * - `sector_name` 为空 → **「未归类（无板块）」**：项目尚未归入任何板块。
 *   这是**诚实标签而非错误态** —— 后端本就不强制每个项目都有板块，
 *   界面如实标注即可，不该用告警色把它渲染成"出了问题"。
 *
 * 另注：本组件只服务项目池（列表 + 详情），拿到的是**项目**数据；
 * 「未关联 / 未命中项目池」是**事件**的语义，事件详情里由
 * `MonitorEventDetailSheet` 自行渲染，不要与这里混为一谈。
 */
export function SectorCell({ sectorName }: { sectorName: string | null | undefined }) {
  if (sectorName) return <span className="text-foreground/85">{sectorName}</span>;
  return (
    <span className="text-muted-foreground" title="该项目尚未归入任何板块">
      未归类（无板块）
    </span>
  );
}

/** 项目优先级（A/B/C）。A 级用琥珀色 —— 与商机卡片上的重点标记同一套语言。 */
export function ProjectPriorityBadge({ priority }: { priority: string }) {
  const tone =
    priority === "A"
      ? "border-amber-300 bg-amber-50 text-amber-800"
      : priority === "B"
        ? "border-sky-200 bg-sky-50 text-sky-800"
        : "border-border bg-muted/70 text-muted-foreground";
  return (
    <Badge variant="outline" className={tone}>
      {priority}
    </Badge>
  );
}

/**
 * 项目「长期无动态」徽章（≥60 天未命中任何事件）。
 *
 * 这是**观察提示，不是错误态** —— 慢变量的大项目本就可能几个月没有新增动态，
 * 用告警红会制造无谓的紧迫感，也会淹没真正需要处理的红色提示。
 * 所以取中性色，只求「一眼可辨」。悬停显示具体天数。
 *
 * `is_stagnant` 为 false、或 `days` 为 null（**从无事件**，没有基准日）时都不渲染 ——
 * 不占位、不编造天数。
 */
export function ProjectStagnantBadge({
  isStagnant,
  days,
}: {
  isStagnant: boolean;
  days: number | null;
}) {
  if (!isStagnant || days === null) return null;
  return (
    <Badge
      variant="outline"
      className="border-border bg-muted text-muted-foreground"
      title={`已 ${days} 天无动态`}
    >
      <Hourglass className="size-3" />
      停滞
    </Badge>
  );
}

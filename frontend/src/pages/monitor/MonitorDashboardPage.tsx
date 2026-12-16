import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  ChevronRight,
  ExternalLink,
  Flame,
  Inbox,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";

import {
  fetchAllEvents,
  monitorApi,
  MONITOR_FETCH_CAP,
  MONITOR_PAGE_MAX,
  type MonitorEventListItem,
} from "@/api/monitor";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { ConvertToOpportunityDialog } from "@/components/monitor/ConvertToOpportunityDialog";
import { EventMarkButtons } from "@/components/monitor/EventMarkButtons";
import { ManualIngestButton } from "@/components/monitor/ManualIngestButton";
import { MonitorEventCard, showWinningOrg } from "@/components/monitor/MonitorEventCard";
import { MonitorEmptyGuide } from "@/components/monitor/MonitorEmptyGuide";
import { MonitorEventDetailSheet } from "@/components/monitor/MonitorEventDetailSheet";
import { MonitorViewTabs } from "@/components/monitor/MonitorViewTabs";
import { MonitorBottomPanel } from "@/components/monitor/MonitorBottomPanel";
import { MONITOR_COLLECTION_GUIDE_ID } from "@/content/onboarding";
import { EventTypeIcon } from "@/components/common/badges";
import {
  EMPTY_MONITOR_FILTERS,
  MonitorFilterPanel,
  hasActiveFilter,
  subtractDaysIso,
  toEventListParams,
  type MonitorFilterState,
  type ViewIntent,
} from "@/components/monitor/MonitorFilters";
import {
  pickFocusEvents,
  type FocusTier,
  type IngestWindow,
} from "@/components/monitor/monitorFocus";
import {
  buildStreamOptions,
  isRenewalOnly,
  sortStreamEvents,
  streamTypeMatches,
  type StreamTypeKey,
} from "@/components/monitor/monitorStream";
import { Button } from "@/components/ui/button";
import { dueOffsetText, formatDateRange, formatDateSmart, parseISODate, todayISO } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 片区动态看板主页（V2.1 信息层级重构 / V2.4 一次取全 + 本地切片 / V2.7 单流）。
 *
 * 专家建议的三个手术：
 * 1. 顶部加「值得关注」区（**判据见 `monitorFocus.ts`**，最多 3 条紧凑条）
 * 2. 去掉分组大外框，改为"图标 + 标题 + 数量 + 分隔线 + 卡片"
 * 3. ~~每组默认展示 4 条~~（V2.7 随分组一起撤掉）
 * 附加：采集状态默认折叠（见底部 MonitorBottomPanel）
 *
 * V2.4：取数改为**一次取全 + 本地切片**（见 `fetchAllEvents`），翻页不再发请求。
 *
 * V2.7：五个分类分区 → **一条按日期倒序的单流 + 一行类型筛选条**。
 * 分组分区与"分类内各自翻页"整体撤掉（换来时间轴视角：变化发生在时间轴上，
 * 不在分类轴上 —— 一类一类看，永远看不出"09-13 那天新进来 6 条"）。
 * 代价是分类内翻页没有了，改由**一个分页器**管这条单流；它仍是本地切片，不发请求。
 */
/** 单流每页条数（本地切片，不发请求）。 */
const STREAM_PAGE_SIZE = 20;
/** 到期提醒分区默认展示条数；更多走「查看全部」/ 存量合同。 */
const RENEWAL_PREVIEW = 5;
/** 到期提醒单次取数上限（后端 `page_size` 上限即 100，取满是为了让最近的到期落在这一次取数内）。 */
const RENEWAL_FETCH_SIZE = 100;

/**
 * `?event=` 参数 → 事件 id。
 *
 * 非数字 / 非正数一律当"没给"处理：一个坏 URL 不应该让页面报错或开出空抽屉，
 * 静默退回默认视图即可（与 `_opportunity_conditions` 对越界取值回落到默认范围同一思路）。
 */
function parseEventParam(raw: string | null): number | null {
  if (!raw) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

export function MonitorDashboardPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();

  const [filters, setFilters] = useState<MonitorFilterState>(() => ({
    ...EMPTY_MONITOR_FILTERS,
    projectId: searchParams.get("project_id") ?? "",
    confidence: searchParams.get("confidence") ?? "",
  }));

  const [detailEventId, setDetailEventId] = useState<number | null>(() =>
    parseEventParam(searchParams.get("event")),
  );
  const [detailFallback, setDetailFallback] = useState<MonitorEventListItem | null>(null);
  const [convertTarget, setConvertTarget] = useState<{
    eventId: number;
    title: string;
    customerId: number | null;
  } | null>(null);

  // 单流的类型筛选（**本地筛选，不改请求**）与当前页
  const [streamType, setStreamType] = useState<StreamTypeKey>("all");
  const [streamPage, setStreamPage] = useState(1);
  // 到期提醒专区的展开态（默认只展示最近到期的 RENEWAL_PREVIEW 条）
  const [renewalExpanded, setRenewalExpanded] = useState(false);

  const summaryQuery = useQuery({
    queryKey: ["monitor", "latest"],
    queryFn: () => monitorApi.latest(),
  });

  /**
   * 用户是否已经对**视图**做过显式选择（点了快捷项 / 改了采集时间 / 清空了筛选）。
   *
   * 默认视图是「近三天」，它的区间要等 `/monitor/latest` 返回、拿到最近采集日才算得出来。
   * 这里**不把默认区间写进 `filters`**，而是用下面的 `effectiveFilters` 派生 ——
   * 没有异步回写，就不存在"默认区间在返回时把用户的选择覆盖回去"的竞态。
   */
  const [viewDecided, setViewDecided] = useState(false);

  /**
   * 默认采集区间（= 最近采集日往前 2 天 → 最近采集日，含头含尾 3 天）。
   * **与「近三天」快捷项同源**：都取 `latest_collected_date`，不用自然日今天 ——
   * 口径不一致正是「高亮说全部、数字却是近三天」这类谎话的来源。
   */
  const defaultCollectedFrom = summaryQuery.data?.latest_collected_date
    ? subtractDaysIso(summaryQuery.data.latest_collected_date, 2)
    : "";
  const defaultCollectedTo = summaryQuery.data?.latest_collected_date ?? "";

  /**
   * 实际生效的筛选 = 用户的 `filters`（+ 尚未选择视图时的默认近三天区间）。
   *
   * 所有取数、摘要与基线比较都读它，保证"看到的"与"请求的"是同一个对象；
   * 用户一旦显式选过视图（`viewDecided`），就原样使用用户的选择，默认区间不再插手。
   */
  const effectiveFilters = useMemo<MonitorFilterState>(
    () =>
      viewDecided || defaultCollectedFrom === ""
        ? filters
        : { ...filters, collectedFrom: defaultCollectedFrom, collectedTo: defaultCollectedTo },
    [filters, viewDecided, defaultCollectedFrom, defaultCollectedTo],
  );
  /**
   * 筛选条改动。带视图意图时同步「用户已选视图」，让默认区间不再插手：
   * `viewIntent === true` 表示选了非默认视图；`false` 表示回到默认视图（近三天），
   * 此时把区间交还给默认值派生，采集日刷新时也能跟上。
   */
  function handleFiltersChange(next: MonitorFilterState, intent?: ViewIntent) {
    if (intent?.viewIntent !== undefined) setViewDecided(intent.viewIntent);
    setFilters(next);
  }

  useEffect(() => {
    // 筛选一变，单流的页码作废（本地切片的口径变了），回到第一页
    setStreamPage(1);
    setRenewalExpanded(false);
  }, [effectiveFilters]);

  /**
   * 「合同到期提醒」（`renewal`）的拆分策略。
   *
   * renewal 的 `event_date` 是合同的**未来到期日**，而事件流按 `event_date DESC` 排序
   * —— 它们永远排在最前，条数一多就把真正的片区动态整页挤出首屏。所以主事件流默认
   * 把它排除，另起一次请求、单独分区展示（见 `renewalQuery`）。
   *
   * **显式筛选优先**：用户在筛选面板里显式勾了 renewal，就不再排除、也不再单独分区
   * （否则会出现「我明明筛了合同到期，列表里却没有」）。显式勾了别的类型时，内部排除
   * 本就多余，但仍照常带上，避免两处规则互相覆盖。
   */
  const explicitTypeFilter = filters.eventTypes.length > 0;
  const excludeRenewalFromMain = !filters.eventTypes.includes("renewal");
  const showRenewalSection = !explicitTypeFilter;

  /**
   * 主事件流的**基准入参**（不含翻页）。
   *
   * 列表「取全」与 facets 共用这一份 —— 该模块的硬规则是「facets 必须与列表同一份参数」。
   * 早先 facets 漏传 `exclude_event_types`，于是面板口径与列表口径悄悄分了家；
   * 现在两者都从 `baseParams` 派生，这类漂移不再可能。
   */
  const baseParams = useMemo(
    () => ({
      ...toEventListParams(effectiveFilters, 1, MONITOR_PAGE_MAX),
      exclude_event_types: excludeRenewalFromMain ? ["renewal"] : undefined,
    }),
    [effectiveFilters, excludeRenewalFromMain],
  );

  /**
   * 主事件流：一次**取全**（见 `fetchAllEvents`），**单流**在本地切片与翻页。
   *
   * 取全的代价是最坏 `MONITOR_FETCH_CAP / 100` 次请求；换来的是翻页零请求、
   * 以及筛选条计数与列表同源。`truncated` 为真时如实提示（不静默截断）。
   */
  const eventsQuery = useQuery({
    queryKey: ["monitor", "events-all", baseParams],
    queryFn: () => fetchAllEvents(baseParams, MONITOR_FETCH_CAP),
  });

  /**
   * facets 仍服务于**筛选面板**（维度的取值与条数），以及空状态判据 `archived_matched`；
   * 筛选条计数**不再**取它 —— 那正是「本页 N / 共 M」两个口径拼一句的病根。
   */
  const facetsQuery = useQuery({
    queryKey: ["monitor", "event-facets", baseParams],
    queryFn: () => monitorApi.eventFacets(baseParams),
  });

  /**
   * 到期提醒专区的取数 —— 独立于主事件流的分页。
   *
   * 排序要留意：接口只有 `event_date DESC` 一种顺序，而 renewal 的 event_date 是未来
   * 到期日 —— DESC 恰好把「最久之后才到期」排在最前，与「最先到期的最紧急」相反。
   * 要拿到最近到期的那些，只能取 **DESC 的最后一页**（最后一页 = 最小的到期日），
   * 再在本地按到期日升序排。总数不超过单页上限时，第一页就是全部。
   */
  const renewalBaseParams = useMemo(
    () => ({
      ...toEventListParams(effectiveFilters, 1, RENEWAL_FETCH_SIZE),
      event_types: ["renewal"],
    }),
    [effectiveFilters],
  );

  const renewalQuery = useQuery({
    queryKey: ["monitor", "renewal-section", renewalBaseParams],
    enabled: showRenewalSection,
    queryFn: async () => {
      const first = await monitorApi.events({
        ...renewalBaseParams,
        page: 1,
        page_size: RENEWAL_FETCH_SIZE,
      });
      if (first.total <= RENEWAL_FETCH_SIZE) return first;
      const lastPage = Math.ceil(first.total / RENEWAL_FETCH_SIZE);
      return monitorApi.events({
        ...renewalBaseParams,
        page: lastPage,
        page_size: RENEWAL_FETCH_SIZE,
      });
    },
  });
  const archivedMatched = facetsQuery.data?.archived_matched ?? 0;

  const contractQuery = useQuery({
    queryKey: ["monitor", "contract"],
    queryFn: () => monitorApi.contract(),
    staleTime: 30 * 60_000,
  });

  const summary = summaryQuery.data;
  /** 已取全的条目（触达上限时是**前 cap 条**，见 `truncatedEvents`）。 */
  const events = eventsQuery.data?.items ?? [];
  /** 服务端报的真实命中总数（不受上限影响）。筛选条计数一律出自本地 `events`。 */
  const total = eventsQuery.data?.total ?? 0;
  /** 触达取数上限：命中数超过 `MONITOR_FETCH_CAP`，只加载了前 cap 条。 */
  const truncatedEvents = eventsQuery.data?.truncated ?? false;

  // 到期提醒分区：数据按**到期日升序**（最近的到期先看）。取数是「最后一页」，见 renewalQuery。
  const renewalEvents = useMemo(() => {
    return [...(renewalQuery.data?.items ?? [])].sort((a, b) => {
      if (a.event_date === b.event_date) return 0;
      return a.event_date < b.event_date ? -1 : 1;
    });
  }, [renewalQuery.data]);
  const renewalTotal = showRenewalSection ? (renewalQuery.data?.total ?? 0) : 0;
  const hasRenewal = renewalTotal > 0;

  /**
   * 判「新」的时间窗 —— 与「近三天」快捷项**同一个窗口**（最近采集日往前 2 天 → 最近采集日）。
   *
   * 注意它锚的是**最近采集日**（`latest_collected_date`），不随用户切视图而变：
   * 「这条是这次新进来的」是这一行的**固有属性**，不该因为筛了板块、切到「全部」就改口。
   * 反过来，若把它锚在"当前视图/当前列表"上，同一行在不同筛选下会一会儿带 ⚡ 一会儿不带。
   */
  const ingestWindow = useMemo<IngestWindow>(
    () => ({ from: defaultCollectedFrom, to: defaultCollectedTo }),
    [defaultCollectedFrom, defaultCollectedTo],
  );

  /**
   * 「值得关注」：三档降级阶梯（判据见 `monitorFocus.ts`），最多 3 条。
   * `tier` 用来把**当前命中的那一档规则**如实写在界面上 —— 规则写在明处，才可被质疑。
   */
  const focus = useMemo(() => pickFocusEvents(events, ingestWindow), [events, ingestWindow]);

  /**
   * 行上 ⚡ 的**唯一来源**：上面那份「值得关注」名单的 id 集合。
   *
   * 刻意不在行组件里另算判据 —— 那样第 ① 档为空时（生产实测最近三天就是 0 条）
   * 整页一条闪电都没有，⚡ 就成了不会亮的死图标。以名单为准，两者**恒等**：
   * 榜上有 ⚡，行上也一定有；榜上只有 3 个名额，所以它仍然稀有。
   */
  const focusIds = useMemo(() => new Set(focus.items.map((event) => event.id)), [focus]);

  /**
   * 单流的类型筛选条。
   *
   * 计数一律出自**已取全的 `events`**（同一份数据）：筛选条上的数字与列表里的行同源，
   * 不可能出现"标签说 14 条、点进去 9 条"。用户显式限定类型时 `events` 本身已过滤，
   * 交集逻辑随之消失。
   */
  const streamOptions = useMemo(() => buildStreamOptions(events), [events]);

  /**
   * 当前生效的类型筛选。
   *
   * 用"找不到就退回全部"而不是断言存在：`streamOptions` 的「合同到期」只在真有到期提醒时
   * 才出现，用户先点了它、再改筛选就可能让它消失 —— 那时不能让列表静静筛空。
   */
  const activeStreamKey: StreamTypeKey =
    streamOptions.find((option) => option.key === streamType)?.key ?? "all";
  /** 选中项的名字（列表口径那句话要用它说"只看哪一类"）。 */
  const activeStreamLabel =
    streamOptions.find((option) => option.key === activeStreamKey)?.label ?? "全部类型";

  /**
   * 单流：本地按类型筛选 + 本地排序（`event_date` 从新到旧）。
   *
   * 组内排序（V2.1，m4 §3.2）：**事件时间从新到旧**——看板的意义是"最新的动态优先"。
   * 接口侧默认已按 `event_date DESC` 返回，这里再显式排一次，保证顺序不依赖接口实现的
   * 隐式次序。唯一例外是「合同到期」：它的 `event_date` 是**未来的到期日**，按降序会把
   * 最远到期的排最前——与到期雷达"最先到期的最紧急"相悖，故特排为到期日升序
   * （见 `sortStreamEvents`）。
   */
  const streamList = useMemo(
    () => sortStreamEvents(events.filter((event) => streamTypeMatches(event, activeStreamKey))),
    [events, activeStreamKey],
  );
  /** 看的是合同到期时，日期要反过来说（到期日由近到远），标题行随之换口径。 */
  const streamRenewalOnly = isRenewalOnly(streamList);

  /** 页码兜底：条目数变少时页码不得超过实际页数，否则会切出空页。 */
  const streamPages = Math.max(1, Math.ceil(streamList.length / STREAM_PAGE_SIZE));
  const streamCurrentPage = Math.min(Math.max(1, streamPage), streamPages);
  const streamVisible = streamList.slice(
    (streamCurrentPage - 1) * STREAM_PAGE_SIZE,
    streamCurrentPage * STREAM_PAGE_SIZE,
  );

  /** 打开事件详情抽屉的转换目标（单流与「值得关注」区共用同一形态）。 */
  function openConvert(event: MonitorEventListItem) {
    setConvertTarget({
      eventId: event.id,
      title: event.title,
      customerId: event.customer?.id ?? null,
    });
  }

  /**
   * 事件详情抽屉与 URL 的**双向同步**（`?event={id}`）。
   *
   * 为什么要这一步：商机的来源徽章「片区动态」要能**跳回具体那条事件**
   * （设计稿 §2.4 R7 的跳转目标）。若事件详情只住在组件 state 里，
   * 外部链接就无法打开它 —— 徽章只能跳到看板首页，用户还得自己在几百条里找，
   * 「来源可自证」就是一句空话（§9 第 7 条把深链纳入本次迭代）。
   *
   * 同步方向：
   * - URL → state：深链进入、浏览器前进/后退都走这里；
   * - state → URL：打开用 push（这样「返回」= 关闭抽屉，符合直觉），
   *   关闭用 replace（不在历史里留下一条"关了又开"的空档）。
   */
  useEffect(() => {
    setDetailEventId(parseEventParam(searchParams.get("event")));
  }, [searchParams]);

  /** 打开抽屉，并把事件 id 写进 URL。 */
  function openDetail(event: MonitorEventListItem) {
    setDetailFallback(event);
    setDetailEventId(event.id);
    writeEventParam(event.id, false);
  }

  /** 关闭抽屉，并从 URL 移除 `?event=`（保留其它筛选参数）。 */
  function closeDetail() {
    setDetailEventId(null);
    writeEventParam(null, true);
  }

  function writeEventParam(id: number | null, replace: boolean) {
    const next = new URLSearchParams(searchParams);
    if (id === null) next.delete("event");
    else next.set("event", String(id));
    setSearchParams(next, { replace });
  }

  /**
   * 「接采集」的落点：滚动到底部「采集指南与契约」并短暂高亮。
   *
   * 两个触发源共用这一个动作：
   * 1. 新手向导第 3 屏「去看采集指南」—— 它把用户从别的页面带过来，用路由 state 传意图；
   * 2. 场景内其它入口（将来）。
   *
   * 采集指南本身是可折叠的，我们没有（也不该）从外部去控制它的开合，
   * 所以只负责把它带到视野里并给出一次视觉提示，点不点开交给用户。
   */
  const collectionGuideRef = useRef<HTMLDivElement | null>(null);
  const guidePulseTimer = useRef<number | null>(null);
  /** 向导带来的滚动意图的延迟定时器。用 ref 而非 effect 返回值持有，
   *  因为触发它的那个 effect 会被我们自己发起的 state 清理再次执行、从而误清定时器。 */
  const collectionFocusTimer = useRef<number | null>(null);
  const [guidePulse, setGuidePulse] = useState(false);

  useEffect(() => {
    return () => {
      if (guidePulseTimer.current !== null) window.clearTimeout(guidePulseTimer.current);
      if (collectionFocusTimer.current !== null) window.clearTimeout(collectionFocusTimer.current);
    };
  }, []);

  function goToCollectionGuide() {
    collectionGuideRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    setGuidePulse(true);
    if (guidePulseTimer.current !== null) window.clearTimeout(guidePulseTimer.current);
    guidePulseTimer.current = window.setTimeout(() => setGuidePulse(false), 1800);
  }

  /**
   * 消化向导带来的「滚动到采集指南」意图（`location.state.focusCollectionGuide`）。
   *
   * 为什么用路由 state 而不是查询参数：这只是一次性动作指令，不是页面状态 ——
   * 写进 URL 会让"刷新/分享链接"也触发一次滚动，那没有意义。用 state 表达、
   * **处理完立刻清掉**（replace），所以后退再回来不会重复滚动。
   *
   * 延迟一拍再滚：`MonitorBottomPanel` 要在首屏渲染后才在文档流里就位，
   * 立刻滚会滚到一个还不存在的位置。
   */
  const collectionFocusHandled = useRef(false);
  useEffect(() => {
    const state = location.state as { focusCollectionGuide?: boolean } | null;
    if (!state?.focusCollectionGuide || collectionFocusHandled.current) return;
    collectionFocusHandled.current = true;
    navigate({ pathname: location.pathname, search: location.search }, { replace: true, state: null });
    if (collectionFocusTimer.current !== null) window.clearTimeout(collectionFocusTimer.current);
    collectionFocusTimer.current = window.setTimeout(goToCollectionGuide, 150);
    // goToCollectionGuide 是组件内稳定的函数声明，不入依赖；这里只关心意图是否到达。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.state]);

  /*
    到期提醒专区（独立请求、独立分区，不占主事件流的分页名额）。
    位置在**整页最下方**（全部分组 + 主分页之后）—— 它不抢首屏注意力，
    但仍是同页可达的独立分区；主事件流为空、只有到期提醒时也照常出现。
  */
  const renewalSectionNode = hasRenewal ? (
    <RenewalSection
      items={renewalEvents}
      total={renewalTotal}
      expanded={renewalExpanded}
      onToggle={() => setRenewalExpanded((value) => !value)}
      onOpenDetail={openDetail}
    />
  ) : null;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="片区动态"
        subtitle="发现片区变化，识别潜在商机"
        actions={<MonitorViewTabs active="dashboard" />}
        toolbar={
          /*
            模块动作独占第二行：手动采集是「这一页能做什么」层面的动作，
            不属于视图切换。与 Tab 分开后，分段控件不再和普通按钮挤在一行，
            视觉高度也就不会错落。
          */
          summary?.manual_trigger_available ? (
            <ManualIngestButton
              disabled={summary?.pipeline_running}
              runningRunId={summary?.pipeline_run_id}
            />
          ) : undefined
        }
      />

      <MonitorFilterPanel
        value={effectiveFilters}
        onChange={handleFiltersChange}
        mode="full"
        total={total}
        defaultCollectedFrom={defaultCollectedFrom}
        defaultCollectedTo={defaultCollectedTo}
        defaultViewPending={!viewDecided && summaryQuery.isLoading}
      >
        {eventsQuery.isLoading ? (
          <p className="py-6 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
        ) : eventsQuery.isError ? (
          <StateBlock
            tone="danger"
            icon={AlertTriangle}
            title="动态加载失败"
            description="这是工作台读取数据失败（与采集器无关）。请稍后重试；若持续失败请检查后端服务与数据库。"
          />
        ) : events.length === 0 && !hasRenewal ? (
          archivedMatched > 0 && !filters.includeArchived ? (
            <StateBlock
              icon={Archive}
              title="当前筛选下的动态均已归档"
              description={`有 ${archivedMatched} 条事件因归档而隐藏。归档的语义是「我看过了 / 不关心」，事件本身从未删除；需要复查时把它们显示出来即可。`}
              action={
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setFilters((current) => ({ ...current, includeArchived: true }))}
                >
                  显示已归档的 {archivedMatched} 条
                </Button>
              }
            />
          ) : hasActiveFilter(
              effectiveFilters,
              defaultCollectedFrom,
              defaultCollectedTo,
            ) ? (
            <StateBlock
              icon={Inbox}
              title="当前筛选条件下没有事件"
              description="放宽条件或清空筛选看看。"
            />
          ) : (
            <MonitorEmptyGuide contract={contractQuery.data} />
          )
        ) : (
          <div className="flex flex-col gap-3">
            {events.length === 0 ? (
              /*
                主事件流为空、但到期提醒有数据 —— 不能沿用「暂无动态」的大空状态
                （上方专区明明有事件），只给一句说明 + 归档的快捷入口。
              */
              <>
                <div className="rounded-md border border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
                  除「合同到期提醒」外，本次筛选暂无其它动态。
                  {archivedMatched > 0 && !filters.includeArchived ? (
                    <>
                      {" "}
                      另有 {archivedMatched} 条已归档，
                      <button
                        type="button"
                        className="text-primary underline-offset-2 hover:underline"
                        onClick={() => setFilters((current) => ({ ...current, includeArchived: true }))}
                      >
                        显示
                      </button>
                      。
                    </>
                  ) : null}
                </div>
                {renewalSectionNode}
              </>
            ) : (
              <>
                {/* ========== 手术1: 「值得关注」——紧凑提示条（不是第二份列表） ========== */}
                <FocusSection
                  focus={focus}
                  ingestWindow={ingestWindow}
                  judgedCount={events.length}
                  filtered={hasActiveFilter(
                    effectiveFilters,
                    defaultCollectedFrom,
                    defaultCollectedTo,
                  )}
                  onOpenDetail={openDetail}
                  onConvert={openConvert}
                />

                {/*
                  触达取数上限时的**如实提示**（不静默截断）：命中数超过上限，只加载了前 cap 条，
                  筛选条计数与列表因此只覆盖已加载的部分。说清楚「共多少 / 加载了多少 / 怎么办」。
                */}
                {truncatedEvents ? (
                  <p className="rounded-md border border-amber-300/70 bg-amber-50/60 px-3 py-2 text-[12px] text-amber-800">
                    当前筛选命中 {total} 条，超过单次加载上限 {MONITOR_FETCH_CAP} 条；
                    已加载前 {events.length} 条，筛选条计数与列表仅覆盖这部分。其余请用筛选（板块 / 类型 / 时间 / 关键词）缩小范围后查看。
                  </p>
                ) : null}

                {/*
                  ========== 单流（V2.7）==========
                  五个分类分区收成**一条按日期从新到旧的动态流**，分类改为上面那行可点的筛选条。

                  为什么：变化发生在**时间轴**上，不在分类轴上 —— 一类一类看，
                  永远看不出"09-13 那天新进来 6 条"。

                  代价（用户已知并接受）：分类内各自翻页没有了，改由**一个分页器**管这条单流。
                  它仍然是本地切片 —— 数据由 `fetchAllEvents` 一次取全，翻页不发请求。
                */}
                <section className="flex flex-col gap-4">
                  {/* 一行两用：类型筛选条 + 这条列表的口径（不与条数重复；说明独占一行会把数据压到半屏之下）。 */}
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                    {/* 类型筛选条：**本地筛选**，点一下只换列表、不改请求 */}
                    <div
                      className="flex flex-wrap items-center gap-1.5"
                      role="group"
                      aria-label="按类型筛选动态"
                    >
                      {streamOptions.map((option) => {
                        const on = option.key === activeStreamKey;
                        /*
                          0 条的档位给一个**看得出来的「现在没内容」**：框线照旧是实线（与别的档位同形，
                          真机 1px 锐线下也不会被读成「占位、没加载完」），整格降到 70% 不透明度；
                          「有内容但未选中」是实心深字，「0 条」是整格发灰 —— 两者一眼可辨。

                          框线为什么不用全站最浅的那一档线色：它再叠 70% 不透明度就等于没有。
                          上一版是「1px 虚线 + 最浅线色」，实拍像素扫描整格读成纯白，正是栽在这里；
                          换成比它深一档的辅助文字色，乘完 70% 才落回与其它档位相近的墨量。

                          选中项永不当成空档（!on）—— 否则用户会被困在一个点不动的筛选里。
                        */
                        const empty = option.count === 0 && !on;
                        return (
                          <button
                            key={option.key}
                            type="button"
                            aria-pressed={on}
                            disabled={empty}
                            title={empty ? `当前筛选下没有「${option.label}」的动态` : undefined}
                            onClick={() => {
                              setStreamType(option.key);
                              setStreamPage(1);
                            }}
                            className={cn(
                              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[12px] transition-colors",
                              on
                                ? "border-primary/45 bg-secondary font-medium text-secondary-foreground"
                                : empty
                                  ? "cursor-not-allowed border-muted-foreground/20 text-foreground/75 opacity-70"
                                  : "border-border text-foreground/75 hover:border-primary/30 hover:text-foreground",
                            )}
                          >
                            {option.label}
                            <span
                              className={cn(
                                "tabular-nums text-[11.5px]",
                                on ? "text-secondary-foreground" : "text-muted-foreground",
                              )}
                            >
                              {option.count}
                            </span>
                          </button>
                        );
                      })}
                    </div>

                    {/* 这条列表的口径：范围 + 排序。条数不在这里（上面「命中 N 条」说过）。 */}
                    <span className="text-[12px] text-muted-foreground">
                      {activeStreamLabel === "全部类型" ? "本次筛选" : `只看「${activeStreamLabel}」`}
                      {" · "}
                      {streamRenewalOnly ? "按到期日由近到远" : "按日期从新到旧"}
                    </span>

                    {/*
                      一行最小说明，把同屏并存的三种口径串起来（**只说关系，不列具体对应**）：
                      筛选条是分组、行里写的是具体类型、色条是机会 / 背景。
                      为什么不列"哪个分组含哪几种类型"：产品还没定「其他动态」要不要拆，
                      列成清单就会在拆分那天变成一句错话；只讲关系则拆分后依然成立。
                    */}
                    <span className="ml-auto hidden text-[11.5px] text-muted-foreground sm:inline">
                      行内写的是具体类型，上方筛选条按分组 · 色条：蓝＝机会类，灰＝背景类
                    </span>
                  </div>

                  {streamList.length === 0 ? (
                    <p className="rounded-md border border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
                      这一类型在当前筛选下没有动态。点「全部类型」看其它类型。
                    </p>
                  ) : (
                    <>
                      {/*
                        行分隔：1px 的分隔线（`slate-300`）。
                        为什么不用全站的卡片边框色 `--border`（#e2ebf4）：那一条与白底只差 29 个
                        色阶，是本页最浅的一档线 —— 一屏 8 行、行间全是留白时，它在大屏上读起来
                        就是"没有分隔"（早先还叠了 60% 透明，实拍采样下来整段全白）。
                        行分隔的活儿是"让眼睛知道下一行从哪儿开始"，所以比卡片边框深一档，
                        但仍是 1px 的细线、仍是最浅的一档之一 —— 不是表格里的实线。
                      */}
                      <div className="divide-y divide-slate-300 border-y border-slate-300">
                        {streamVisible.map((event) => (
                          <MonitorEventCard
                            key={event.id}
                            event={event}
                            // ⚡ = 在「值得关注」名单里（同一份名单，最多 3 条），恒等
                            worthAttention={focusIds.has(event.id)}
                            onOpenDetail={openDetail}
                            onConvert={openConvert}
                            variant="row"
                          />
                        ))}
                      </div>

                      {/* 一个分页器管这条单流。数据已在本地，翻页只做切片，不发请求。 */}
                      <Pagination
                        page={streamCurrentPage}
                        pageSize={STREAM_PAGE_SIZE}
                        total={streamList.length}
                        onPageChange={setStreamPage}
                      />
                    </>
                  )}
                </section>

                {/* 到期提醒压轴：单流都在它之上，不抢首屏注意力 */}
                {renewalSectionNode}
              </>
            )}
          </div>
        )}
      </MonitorFilterPanel>

      {/* 采集指南锚点容器：供「快速上手」第 5 步滚动定位 + 短暂高亮。 */}
      <div
        id={MONITOR_COLLECTION_GUIDE_ID}
        ref={collectionGuideRef}
        className={cn(
          "scroll-mt-4 rounded-lg transition-shadow duration-300",
          guidePulse && "ring-2 ring-primary/45",
        )}
      >
        <MonitorBottomPanel summary={summary} contract={contractQuery.data} />
      </div>

      <MonitorEventDetailSheet
        eventId={detailEventId}
        fallback={detailFallback}
        onClose={closeDetail}
        onConvert={(eventId, customerId, canConvert) => {
          if (!canConvert) return;
          closeDetail();
          setConvertTarget({
            eventId,
            title: detailFallback?.title ?? "片区动态信号",
            customerId,
          });
        }}
      />

      <ConvertToOpportunityDialog
        open={convertTarget !== null}
        eventId={convertTarget?.eventId ?? null}
        eventTitle={convertTarget?.title ?? ""}
        defaultCustomerId={convertTarget?.customerId ?? null}
        onClose={() => setConvertTarget(null)}
        onCreated={(result) => {
          setConvertTarget(null);
          navigate(`/opportunities/${result.opportunity_id}`);
        }}
      />
    </div>
  );
}

/**
 * 「值得关注」区（页面顶部）。
 *
 * 形态是**一行一条的紧凑提示条**：标题 + 新鲜度 + 中标单位（若有）+ 项目标签（若有）。
 *
 * 与下方单流的关系：这里**不复制**单流的元信息排版（来源 / 街道 / 客户整行），
 * 所以读起来不像"同一条被抄了两遍"。字段也是刻意瘦下来的 —— 来源、街道、项目 id、
 * 置信度一律留在详情抽屉里（那里本来就有，见 `MonitorEventDetailSheet`），
 * 它们挤占的是标题的宽度，而标题才是决定"要不要点开"的那一项。
 *
 * 三处如实：
 * 1. **规则写在明处**（标题右侧那句）—— 让规则被看见、可被质疑，而不是替用户下
 *    「N 条潜在商机 · 晨会优先跟进」这种页面没算过的结论；
 * 2. **窗口未知时不给结论** —— 判定窗口（最近采集日）还没取回来时，"这条是不是这次
 *    新进来的"一律判否，第 ③ 档会被命中；但那属于**不知道**，不是"今天确实没有"。
 *    此状态只如实说"正在读取"，等窗口就绪再判定（把不知道渲染成没有，是这一区最容易
 *    撒的谎，而它恰好发生在首屏刚打开的那一瞬间）；
 * 3. 第 ③ 档**不凑数也不空着** —— 明说"没有要紧的"，并给出**刚查过什么**（最近一次
 *    采集时间 / 覆盖的窗口 / 参与判定的条数）。这三项都是页面上真实存在的数据，
 *    目的是让这一块读起来是"系统正常、今天确实没有"，而不是一块没填上的面板。
 *
 * 两条读者一定会问、所以必须写在明面上的事（见下面那一行小字）：
 * - **名单为什么只有 2 条** —— 是"只有 2 条符合"，还是"被截到了 3 条上限"？
 *   把该档符合条件的**总条数**写出来，这个问题就不存在了（`focus.matched`）；
 * - **"新进来"是哪门子的新** —— 它说的是**首次入库时间**，与行首那个**事件日期**
 *   不是一回事（命中的两条行首日期可以是 10-08 / 10-05 这样的"老新闻"）。
 */
const FOCUS_RULE_TEXT: Record<FocusTier, string> = {
  1: "最近三天新进来，而且落在项目池的项目上",
  2: "最近三天新进来；项目池里暂时没有对得上的，已放宽（仍不看政策 / 企业 / 其他资讯）",
  3: "",
};

function FocusSection({
  focus,
  ingestWindow,
  judgedCount,
  filtered,
  onOpenDetail,
  onConvert,
}: {
  focus: { items: MonitorEventListItem[]; tier: FocusTier; matched: number };
  /**
   * 判"新"的时间窗（最近采集日往前 3 天 → 最近采集日）。
   * **空串表示窗口未知**（最近采集日还没取回来）—— 与 `monitorFocus.isNewlyIngested`
   * 同一口径，那里也已经写着"不知道就不猜"。
   */
  ingestWindow: IngestWindow;
  /** 本次参与判定的动态条数（已取全的那一份，如实报出，不编造）。 */
  judgedCount: number;
  /** 当前是否带着筛选（决定第 ③ 档怎么说才不撒谎）。 */
  filtered: boolean;
  onOpenDetail: (event: MonitorEventListItem) => void;
  onConvert: (event: MonitorEventListItem) => void;
}) {
  const { items, tier, matched } = focus;
  const windowReady = ingestWindow.from !== "" && ingestWindow.to !== "";
  /** 「刚查过什么」的那半句 —— 只用真实存在的数据（采集日 / 覆盖窗口）。 */
  const windowText =
    `${formatDateSmart(ingestWindow.to)}，往前 3 天` +
    `（${formatDateRange(ingestWindow.from, ingestWindow.to)}）`;

  return (
    <section>
      <div className="mb-1 flex flex-wrap items-center gap-x-2 gap-y-1">
        <Flame className="size-4 shrink-0 text-orange-500" aria-hidden />
        <span className="text-[13.5px] font-semibold text-foreground">值得关注</span>
        {windowReady && FOCUS_RULE_TEXT[tier] ? (
          <span className="text-[12px] text-muted-foreground">{FOCUS_RULE_TEXT[tier]}</span>
        ) : null}
      </div>

      {/*
        两件读者必问的事，一行小字答完（只在真有名单时才有意义）：
        ① "新进来"指首次入库时间，不是事件日期；② 名单为什么只有这几条。
      */}
      {items.length > 0 ? (
        <p className="mb-1.5 text-[11.5px] text-muted-foreground">
          「新进来」指这条动态首次入库的时间，不是它的发布 / 发生日期
          <span className="text-border"> · </span>
          {matched > items.length
            ? `符合条件的共 ${matched} 条，这里只列前 ${items.length} 条`
            : `符合条件的 ${items.length} 条都在这里`}
        </p>
      ) : null}

      {!windowReady ? (
        /*
          窗口未知：**不下结论**。此刻名单必然为空，但那是"还没读到采集窗口"，
          不是"今天没有要紧的"—— 只如实说正在读取，等窗口就绪再判定。
        */
        <div className="rounded-md border border-border bg-muted/25 px-3 py-2 text-[12.5px] leading-relaxed text-muted-foreground">
          <p>正在读取采集窗口…</p>
        </div>
      ) : items.length === 0 ? (
        /*
          第 ③ 档：明说，不凑数、也不空着，并交代**刚查过什么**（采集日 / 窗口 / 条数）。
          带着筛选时改口径 —— 这时"今天没有要紧的"可能是筛选把新动态挡在了外面，
          说"今天没有"就成了假话。
        */
        <div className="rounded-md border border-border bg-muted/25 px-3 py-2 text-[12.5px] leading-relaxed text-muted-foreground">
          <p>{filtered ? "当前筛选下没有要紧的。" : "今天没有要紧的。"}</p>
          <p>
            刚查过：最近一次采集 {windowText}；本次参与判定的动态 {judgedCount} 条。
          </p>
          <p>
            {filtered
              ? "清空筛选可以看最近一次采集的整体情况。"
              : "这里面没有最近三天新进来、又落在项目池的项目上的；放宽到不看政策、企业、其他资讯，也没有。"}
          </p>
        </div>
      ) : (
        <div className="divide-y divide-orange-200/70 overflow-hidden rounded-md border border-orange-200 bg-orange-50/80">
          {items.map((event) => (
            <FocusEventRow
              key={event.id}
              event={event}
              windowTo={ingestWindow.to}
              onOpenDetail={onOpenDetail}
              onConvert={onConvert}
            />
          ))}
        </div>
      )}
    </section>
  );
}

/**
 * 「值得关注」区的**一行**：标题 / 新鲜度 / 中标单位 / 项目标签 + 动作。
 *
 * 为什么动作**常驻可见**（不是 hover 才出）：它是一条"现在去做点什么"的提示，
 * 而且触屏没有 hover，藏起来等于不可用。
 */
function FocusEventRow({
  event,
  windowTo,
  onOpenDetail,
  onConvert,
}: {
  event: MonitorEventListItem;
  /** 判"新"那个窗口的右端（最近采集日），新鲜度文案相对它算。 */
  windowTo: string;
  onOpenDetail: (event: MonitorEventListItem) => void;
  onConvert: (event: MonitorEventListItem) => void;
}) {
  const project = event.project;
  const winningOrg = showWinningOrg(event) ? event.winning_org : null;

  return (
    <div className="flex flex-col gap-1 px-2.5 py-1.5 transition-colors hover:bg-orange-50/60 sm:flex-row sm:items-center sm:gap-2">
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <button
          type="button"
          onClick={() => onOpenDetail(event)}
          title={event.title}
          className="min-w-0 truncate text-left text-[13.5px] font-medium text-foreground underline-offset-2 hover:text-primary hover:underline"
        >
          {event.title}
        </button>

        <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11.5px] text-muted-foreground">
          {/* 日期位：说的是**这次新不新**（首次入库相对最近采集日），不是事件发生日 */}
          <span className="shrink-0 tabular-nums">{freshnessText(event.created_at, windowTo)}</span>
          {project ? (
            <>
              <span className="text-border">·</span>
              {/*
                这一段曾经只是裸的项目名 —— 而命中的动态标题往往就以项目名开头，
                于是它读起来像标题的副本，读者看不出它是"项目"。
                现在把"项目"这两个字写进标签里，它才自证身份。
              */}
              <span
                className="max-w-[240px] truncate rounded-sm bg-background/70 px-1 py-px text-foreground/75"
                title={`命中的项目池项目：${project.name}`}
              >
                项目：{project.priority ? `${project.priority} 级 · ` : ""}
                {project.name}
              </span>
            </>
          ) : null}
          {winningOrg ? (
            <>
              <span className="text-border">·</span>
              <span
                className="max-w-[45%] truncate font-medium text-foreground/80"
                title={`中标/成交/签约单位：${winningOrg}`}
              >
                中标：{winningOrg}
              </span>
            </>
          ) : null}
        </div>
      </div>

      {/* 窄屏下动作换到第二行，标题因此拿到整行宽度；sm 起回到右侧同排。 */}
      <div className="flex shrink-0 items-center gap-0.5 sm:justify-end">
        {event.confidence !== "none" && !event.is_noise ? (
          <Button
            variant="ghost"
            size="sm"
            className="h-6 px-1.5 text-[11.5px] font-medium text-primary hover:bg-primary/10"
            onClick={() => onConvert(event)}
          >
            转商机
          </Button>
        ) : null}
        <EventMarkButtons event={event} variant="icon" />
        {event.url ? (
          <a
            href={event.url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center justify-center rounded-sm p-1 text-muted-foreground transition-colors hover:bg-accent hover:text-primary"
            title={event.url}
          >
            <ExternalLink className="size-3.5" />
          </a>
        ) : null}
      </div>
    </div>
  );
}

/**
 * 到期提醒专区（页面最下方的独立分区）。
 *
 * 形态是**紧凑卡片网格**（窄屏 1 列 / sm 2 列 / xl 3 列）：每张卡只留
 * 客户名 + 合同名 + 剩余天数，一屏能扫完，不再是占满整行的长列表。
 *
 * 与主事件流**分开请求、分开分区**：renewal 的 `event_date` 是未来到期日，
 * 混在主事件流里会因倒序排序永远占满首屏（见 `renewalQuery`）。
 * 排序由调用方保证（到期日升序，最近到期的排在前面）；条数用该请求的 `total`
 * （全量口径），所以「查看全部 N 条」与标题里的数字一致。
 */
function RenewalSection({
  items,
  total,
  expanded,
  onToggle,
  onOpenDetail,
}: {
  /** 已按到期日升序排好的到期事件。 */
  items: MonitorEventListItem[];
  /** 该筛选下的到期事件总数。 */
  total: number;
  expanded: boolean;
  onToggle: () => void;
  onOpenDetail: (event: MonitorEventListItem) => void;
}) {
  const visible = expanded ? items : items.slice(0, RENEWAL_PREVIEW);
  const canExpand = total > RENEWAL_PREVIEW;
  // 接口单页上限（100）小于总数时，展开也只能展示已取到的那一批，如实说明并给出完整台账入口
  const truncated = expanded && items.length < total;

  return (
    <section>
      <div className="mb-2 flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-border/60 pb-1.5">
        <EventTypeIcon eventType="renewal" className="size-4 shrink-0 text-muted-foreground" />
        <span className="text-[14px] font-semibold text-foreground/90">合同到期提醒</span>
        <span className="text-[12px] text-muted-foreground">
          {`共 ${total} 条 · 最近到期的排在前面 · 平时单独收在这里；在「筛选」里选中「合同到期提醒」，它就会并入上面的列表。`}
        </span>
        {canExpand ? (
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={expanded}
            className="ml-auto inline-flex items-center gap-0.5 text-[12px] text-muted-foreground transition-colors hover:text-primary"
          >
            {expanded ? "收起" : `查看全部 ${total} 条`}
            <ChevronRight
              className={cn("size-3.5 transition-transform duration-150", expanded && "rotate-90")}
            />
          </button>
        ) : null}
      </div>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {visible.map((event) => (
          <RenewalCard key={event.id} event={event} onOpenDetail={onOpenDetail} />
        ))}
      </div>

      {truncated ? (
        <p className="mt-2 text-[12px] text-muted-foreground">
          已显示最近到期的 {items.length} 条；其余请到
          <Link to="/monitor/contracts" className="text-primary underline-offset-2 hover:underline">
            存量合同
          </Link>
          查看。
        </p>
      ) : null}
    </section>
  );
}

/**
 * 到期提醒的紧凑卡片：合同名（主标题，字重锚点 + 截断，完整值进 `title`）
 * + 剩余天数徽标（第一行右对齐）；客户名降为次行（次要信息，弱化色）。
 *
 * 主次关系由提醒的**主体**决定：要到期的是"哪份合同/项目"，客户只是它的归属，
 * 因此合同名占第一行主位、客户名退居次行。合同名解析失败时退回整段标题
 * （见 `parseRenewalTitle`），客户名缺失时次行显示「未匹配客户」。
 *
 * 点整卡打开该条**动态详情**：事件列表接口不返回 `contract_id`（它只在详情的
 * `raw_data` 里），存量合同页也不支持按合同深链，所以「进该合同」这一步走既有抽屉；
 * 关注 / 归档 / 转商机等动作也都在抽屉里，卡片因此能压到「一屏可扫完」的高度。
 */
function RenewalCard({
  event,
  onOpenDetail,
}: {
  event: MonitorEventListItem;
  onOpenDetail: (event: MonitorEventListItem) => void;
}) {
  const { customerName, contractName } = parseRenewalTitle(event.title);
  const anchor = event.customer?.name ?? customerName;

  return (
    <button
      type="button"
      onClick={() => onOpenDetail(event)}
      className="flex min-w-0 flex-col gap-1 rounded-md border border-border bg-card px-2.5 py-2 text-left transition-colors hover:border-primary/30 hover:bg-accent/40"
    >
      <div className="flex min-w-0 items-center gap-2">
        <span
          className="min-w-0 flex-1 truncate text-[13px] font-medium text-foreground"
          title={contractName}
        >
          {contractName}
        </span>
        <RenewalDaysBadge event={event} />
      </div>
      <span
        className="min-w-0 truncate text-[12px] text-muted-foreground"
        title={anchor ?? undefined}
      >
        {anchor ?? "未匹配客户"}
      </span>
    </button>
  );
}

/**
 * 剩余天数标签。配色**沿用存量合同页的 `RemainingDaysCell`**（m6 §3.2：
 * ≤30 天橙、已过期红、其余绿），不另立一套。已归档（约等于"这件事已结束"）用中性色 ——
 * 对已处理的合同标红「已超期」会误导用户去处理一件已经结束的事。
 */
function RenewalDaysBadge({ event }: { event: MonitorEventListItem }) {
  const days = daysUntilIso(event.event_date);
  const text = dueOffsetText(days);
  const base = "shrink-0 tabular-nums text-[12px]";
  if (event.is_archived) {
    return <span className={cn(base, "text-muted-foreground")}>{text}</span>;
  }
  if (days < 0) {
    return <span className={cn(base, "font-medium text-destructive")}>{text}</span>;
  }
  if (days <= 30) {
    return <span className={cn(base, "font-medium text-orange-600")}>{text}</span>;
  }
  return <span className={cn(base, "text-emerald-700")}>{text}</span>;
}

/** `event_date` 距今天的天数（今天 = 0，未来为正）。按本地日期算，避开 UTC 差一天。 */
function daysUntilIso(iso: string): number {
  const MS_PER_DAY = 86_400_000;
  return Math.round(
    (parseISODate(iso).getTime() - parseISODate(todayISO()).getTime()) / MS_PER_DAY,
  );
}

/**
 * 从 renewal 事件标题里拆出「客户名 / 合同名」。
 *
 * ⚠️ 这是**唯一来源**：事件列表接口不返回结构化的合同字段（`contract_id` /
 * `contract_name` 只随事件详情返回）。标题由后端 `services/renewal_scan.build_title`
 * 按固定形态拼出：`<阶段前缀> · <客户名> · <合同名>（...到期信息）`，这里按同一形态反向拆。
 * 后端若调整措辞这里要同步；更稳的做法是后端在列表项上补 `contract_name`，前端即可删掉这段解析。
 */
function parseRenewalTitle(title: string): { customerName: string | null; contractName: string } {
  // 去掉结尾的「（…）」括注，剩下的就是「阶段前缀 · 客户名 · 合同名」
  const head = title.replace(/（[^）]*）\s*$/, "").trim();
  const parts = head.split(" · ");
  if (parts.length >= 3) {
    return {
      customerName: parts[1]?.trim() || null,
      contractName: parts.slice(2).join(" · ").trim() || head,
    };
  }
  // 形态不符（后端改过措辞）时如实退回整段标题，不编造
  return { customerName: null, contractName: head || title };
}

/**
 * 一行条目的**新鲜度**文案 —— 说的是"这次新不新"，用的是 `created_at`（首次入库），
 * 不是 `collected_at`（会被重跑改写，见 `monitorFocus.ts`）。
 *
 * 相对**最近采集日**（判"新"那个窗口的右端）算：今天 / 昨天 / N 天前。
 */
function freshnessText(createdAt: string | null, windowTo = ""): string {
  const day = createdAt?.slice(0, 10);
  const anchor = windowTo;
  if (!day || !anchor) return "新进来";
  const days = Math.round(
    (parseISODate(anchor).getTime() - parseISODate(day).getTime()) / 86_400_000,
  );
  if (days <= 0) return "今天新进来";
  if (days === 1) return "昨天新进来";
  return `${days} 天前新进来`;
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ChevronDown,
  Copy,
  Download,
  ListChecks,
  Loader2,
  Pencil,
  Plus,
  Power,
  RotateCcw,
  Upload,
  Users,
} from "lucide-react";
import { useRef, useState, type ChangeEvent } from "react";

import { monitorApi, type ProjectBackup, type ProjectRestoreResult } from "@/api/monitor";
import { orgApi } from "@/api/org";
import { settingsApi, type PublicUrlSource } from "@/api/settings";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { OnboardingReview } from "@/components/help/HelpDrawer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { useToast } from "@/components/ui/toast";
import { APP_VERSION } from "@/config";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * 系统设置（/settings）。
 *
 * ## 为什么从这里开始
 *
 * 三档 · 经营支撑里的「系统设置」原本只有占位页。按 D100 / V0.3 的落地顺序，
 * 第一个搬到这里的真实内容是**组织维护**（小组 + 客户经理）—— 它们与板块、客户
 * 同属「主数据」，但访达频率远低于日常动作面，放在经营支撑一档最合适。
 *
 * ## 页面结构（为后续设置项留位）
 *
 * 页面 = 标题 + 若干 `SettingsSection`。当前有「组织维护」「工作台信息」「帮助」
 * 「项目池数据」四个区块，将来新增设置项只需再追加一个区块，**不动导航与路由** ——
 * 导航仍保持三档结构，本页始终是「系统设置」这唯一的入口。
 *
 * 区块顺序有意让「项目池数据」压尾：那里面的「恢复 JSON」是整页唯一带破坏性的按钮，
 * 放在末尾，不会被新加的区块挤到中间去。新加的「帮助」因此插在它**之前**。
 */
export function SettingsPage() {
  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title="系统设置"
        subtitle="配置与维护类操作的集中入口。低频使用，故收在经营支撑一档。"
      />
      <OrgMaintenanceSection />
      <WorkbenchInfoSection />
      <HelpSection />
      <ProjectPoolDataSection />
    </div>
  );
}

// ============================================================
// 组织维护
// ============================================================

type GroupDraft = { id: number | null; name: string; sortOrder: string };
type ManagerDraft = { id: number | null; name: string; groupId: string; sortOrder: string };

/**
 * 组织维护：小组与客户经理两张表，支持新增 / 改名 / 调序 / 停用启用。
 *
 * 三处后端语义直接决定了这里的交互：
 *
 * 1. **停用是软停用，不是删除**。因此列表必须能同时看到启用与停用的项，
 *    所以取数固定带 `include_inactive=true`（用独立的 query key `["org", ...]`，
 *    绝不能复用下拉用的 `["managers"]` —— 那会让全站下拉冒出已停用的人）。
 * 2. **响应体不含 `sort_order`**（`GroupOut` / `ManagerOut` 只有 id/name/is_active
 *    等）。所以编辑时排序框**留空即「不改动」**，避免每改一次名字就把排序重置一遍。
 * 3. **客户经理的 `group_id` 区分「没传」与「传 null」**。这里统一显式传值：
 *    选了某个组就传 id，选「未分组」就传 null（= 移出小组）。
 */
function OrgMaintenanceSection() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const groupsQuery = useQuery({
    queryKey: ["org", "groups"],
    queryFn: () => orgApi.groups({ include_inactive: true }),
  });

  const managersQuery = useQuery({
    queryKey: ["org", "managers"],
    queryFn: () => orgApi.managers({ include_inactive: true }),
  });

  const [groupDraft, setGroupDraft] = useState<GroupDraft | null>(null);
  const [managerDraft, setManagerDraft] = useState<ManagerDraft | null>(null);
  const [groupError, setGroupError] = useState<string | null>(null);
  const [managerError, setManagerError] = useState<string | null>(null);

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: ["org"] });
    // 下拉列表（走访 / 商机 / 积分 / 客户）共用 ["managers"]，组织变了要同步失效
    void queryClient.invalidateQueries({ queryKey: ["managers"] });
  }

  const saveGroup = useMutation({
    mutationFn: (draft: GroupDraft) => {
      const sortPatch = draft.sortOrder.trim() === "" ? {} : { sort_order: Number(draft.sortOrder) };
      if (draft.id === null) return orgApi.createGroup({ name: draft.name.trim(), ...sortPatch });
      return orgApi.updateGroup(draft.id, { name: draft.name.trim(), ...sortPatch });
    },
    onSuccess: (group, draft) => {
      invalidate();
      toast.success(draft.id === null ? `小组「${group.name}」已创建` : "小组已更新");
      setGroupDraft(null);
    },
    onError: (err) => setGroupError(err instanceof ApiError ? err.detail : "保存失败，请重试"),
  });

  const toggleGroup = useMutation({
    mutationFn: (id: number) => orgApi.toggleGroupActive(id),
    onSuccess: (group) => {
      invalidate();
      toast.success(group.is_active ? `小组「${group.name}」已启用` : `小组「${group.name}」已停用`);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "操作失败，请重试"),
  });

  const saveManager = useMutation({
    mutationFn: (draft: ManagerDraft) => {
      const sortPatch = draft.sortOrder.trim() === "" ? {} : { sort_order: Number(draft.sortOrder) };
      const groupId = draft.groupId === "" ? null : Number(draft.groupId);
      if (draft.id === null) {
        return orgApi.createManager({ name: draft.name.trim(), group_id: groupId, ...sortPatch });
      }
      return orgApi.updateManager(draft.id, {
        name: draft.name.trim(),
        group_id: groupId,
        ...sortPatch,
      });
    },
    onSuccess: (_manager, draft) => {
      invalidate();
      toast.success(draft.id === null ? "客户经理已创建" : "客户经理已更新");
      setManagerDraft(null);
    },
    onError: (err) => setManagerError(err instanceof ApiError ? err.detail : "保存失败，请重试"),
  });

  const toggleManager = useMutation({
    mutationFn: (id: number) => orgApi.toggleManagerActive(id),
    onSuccess: (manager) => {
      invalidate();
      toast.success(manager.is_active ? `「${manager.name}」已启用` : `「${manager.name}」已停用`);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "操作失败，请重试"),
  });

  const groups = groupsQuery.data ?? [];
  const managers = managersQuery.data ?? [];
  const memberCount = (groupId: number) => managers.filter((m) => m.group_id === groupId).length;

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center gap-2">
        <CardTitle>组织维护</CardTitle>
        <span className="text-[12px] text-muted-foreground">
          小组与客户经理是走访、商机、积分的归因维度。停用为软停用：历史记录不受影响、下拉列表隐藏，随时可恢复。
        </span>
      </CardHeader>
      <CardContent>
        {groupsQuery.isLoading || managersQuery.isLoading ? (
          <div className="grid gap-3 lg:grid-cols-2">
            {[0, 1].map((index) => (
              <Skeleton key={index} className="h-52" />
            ))}
          </div>
        ) : groupsQuery.isError || managersQuery.isError ? (
          <StateBlock
            tone="danger"
            icon={AlertTriangle}
            title="组织数据加载失败"
            description="请稍后重试，或确认后端服务是否正常。"
          />
        ) : (
          <div className="grid gap-3 lg:grid-cols-2">
            {/* ---------- 小组 ---------- */}
            <section className="rounded-md border border-border">
              <div className="flex items-center gap-2 border-b border-border px-3 py-2">
                <span className="text-[13px] font-medium">小组</span>
                <span className="text-[12px] text-muted-foreground tabular-nums">{groups.length} 个</span>
                <Button
                  size="sm"
                  variant="outline"
                  className="ml-auto"
                  onClick={() => {
                    setGroupError(null);
                    setGroupDraft({ id: null, name: "", sortOrder: "" });
                  }}
                >
                  <Plus className="size-3.5" />
                  新增小组
                </Button>
              </div>

              {groups.length === 0 ? (
                <p className="px-3 py-4 text-[12.5px] text-muted-foreground">
                  尚未定义小组。小组用于积分榜等按组汇总的场景，可先建一个。
                </p>
              ) : (
                <table className="w-full text-[12.5px]">
                  <thead>
                    <tr className="border-b border-border/70 text-left text-muted-foreground">
                      <th className="px-3 py-1.5 font-normal">小组名</th>
                      <th className="px-3 py-1.5 font-normal text-right">成员</th>
                      <th className="px-3 py-1.5 font-normal">状态</th>
                      <th className="px-3 py-1.5 font-normal">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {groups.map((group) => (
                      <tr
                        key={group.id}
                        className={cn(
                          "border-b border-border/50 last:border-0",
                          !group.is_active && "bg-muted/25",
                        )}
                      >
                        <td className="px-3 py-1.5">
                          <span
                            className={cn(
                              "text-[13px] font-medium",
                              !group.is_active && "text-muted-foreground line-through",
                            )}
                          >
                            {group.name}
                          </span>
                        </td>
                        <td className="px-3 py-1.5 text-right tabular-nums text-muted-foreground">
                          {memberCount(group.id)}
                        </td>
                        <td className="px-3 py-1.5">
                          <StatusCell isActive={group.is_active} />
                        </td>
                        <td className="px-3 py-1.5">
                          <RowActions
                            isActive={group.is_active}
                            pending={toggleGroup.isPending}
                            onEdit={() => {
                              setGroupError(null);
                              setGroupDraft({ id: group.id, name: group.name, sortOrder: "" });
                            }}
                            onToggle={() => toggleGroup.mutate(group.id)}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            {/* ---------- 客户经理 ---------- */}
            <section className="rounded-md border border-border">
              <div className="flex items-center gap-2 border-b border-border px-3 py-2">
                <span className="text-[13px] font-medium">客户经理</span>
                <span className="text-[12px] text-muted-foreground tabular-nums">{managers.length} 人</span>
                <Button
                  size="sm"
                  variant="outline"
                  className="ml-auto"
                  onClick={() => {
                    setManagerError(null);
                    setManagerDraft({ id: null, name: "", groupId: "", sortOrder: "" });
                  }}
                >
                  <Plus className="size-3.5" />
                  新增客户经理
                </Button>
              </div>

              {managers.length === 0 ? (
                <StateBlock
                  className="border-0"
                  icon={Users}
                  title="尚未录入客户经理"
                  description="客户经理是走访与商机的负责人来源，可先录入一位。"
                />
              ) : (
                <table className="w-full text-[12.5px]">
                  <thead>
                    <tr className="border-b border-border/70 text-left text-muted-foreground">
                      <th className="px-3 py-1.5 font-normal">姓名</th>
                      <th className="px-3 py-1.5 font-normal">所属小组</th>
                      <th className="px-3 py-1.5 font-normal text-right">客户数</th>
                      <th className="px-3 py-1.5 font-normal">状态</th>
                      <th className="px-3 py-1.5 font-normal">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {managers.map((manager) => (
                      <tr
                        key={manager.id}
                        className={cn(
                          "border-b border-border/50 last:border-0",
                          !manager.is_active && "bg-muted/25",
                        )}
                      >
                        <td className="px-3 py-1.5">
                          <span
                            className={cn(
                              "text-[13px] font-medium",
                              !manager.is_active && "text-muted-foreground line-through",
                            )}
                          >
                            {manager.name}
                          </span>
                        </td>
                        <td className="px-3 py-1.5 text-muted-foreground">
                          {manager.group_name ?? <span className="text-muted-foreground">未分组</span>}
                        </td>
                        <td className="px-3 py-1.5 text-right tabular-nums text-muted-foreground">
                          {manager.customer_count}
                        </td>
                        <td className="px-3 py-1.5">
                          <StatusCell isActive={manager.is_active} />
                        </td>
                        <td className="px-3 py-1.5">
                          <RowActions
                            isActive={manager.is_active}
                            pending={toggleManager.isPending}
                            onEdit={() => {
                              setManagerError(null);
                              setManagerDraft({
                                id: manager.id,
                                name: manager.name,
                                groupId: manager.group_id === null ? "" : String(manager.group_id),
                                sortOrder: "",
                              });
                            }}
                            onToggle={() => toggleManager.mutate(manager.id)}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
          </div>
        )}
      </CardContent>

      {/* ---------- 小组编辑 ---------- */}
      <Dialog
        open={groupDraft !== null}
        onOpenChange={(open) => {
          if (!open) {
            setGroupDraft(null);
            setGroupError(null);
          }
        }}
      >
        <DialogContent size="sm">
          <DialogHeader>
            <DialogTitle>{groupDraft?.id === null ? "新增小组" : "编辑小组"}</DialogTitle>
          </DialogHeader>

          {groupDraft ? (
            <div className="flex flex-col gap-3">
              <FormField
                label="小组名称"
                htmlFor="group-name"
                required
                hint="不可与已有小组（含已停用的）重名"
                error={groupError}
              >
                <Input
                  id="group-name"
                  value={groupDraft.name}
                  maxLength={50}
                  autoFocus
                  aria-invalid={Boolean(groupError)}
                  onChange={(event) => {
                    setGroupDraft({ ...groupDraft, name: event.target.value });
                    setGroupError(null);
                  }}
                />
              </FormField>

              <FormField
                label="排序"
                htmlFor="group-sort"
                hint={
                  groupDraft.id === null
                    ? "留空则排在末尾；数字越小越靠前"
                    : "留空则不改动排序；数字越小越靠前"
                }
              >
                <Input
                  id="group-sort"
                  type="number"
                  value={groupDraft.sortOrder}
                  onChange={(event) => setGroupDraft({ ...groupDraft, sortOrder: event.target.value })}
                />
              </FormField>
            </div>
          ) : null}

          <DialogFooter>
            <Button variant="outline" size="sm" onClick={() => setGroupDraft(null)}>
              取消
            </Button>
            <Button
              size="sm"
              disabled={saveGroup.isPending || !groupDraft?.name.trim()}
              onClick={() => groupDraft && saveGroup.mutate(groupDraft)}
            >
              {saveGroup.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {groupDraft?.id === null ? "创建" : "保存"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ---------- 客户经理编辑 ---------- */}
      <Dialog
        open={managerDraft !== null}
        onOpenChange={(open) => {
          if (!open) {
            setManagerDraft(null);
            setManagerError(null);
          }
        }}
      >
        <DialogContent size="sm">
          <DialogHeader>
            <DialogTitle>{managerDraft?.id === null ? "新增客户经理" : "编辑客户经理"}</DialogTitle>
          </DialogHeader>

          {managerDraft ? (
            <div className="flex flex-col gap-3">
              <FormField
                label="姓名"
                htmlFor="manager-name"
                required
                hint="可重名；归因靠 id，不靠姓名"
                error={managerError}
              >
                <Input
                  id="manager-name"
                  value={managerDraft.name}
                  maxLength={50}
                  autoFocus
                  aria-invalid={Boolean(managerError)}
                  onChange={(event) => {
                    setManagerDraft({ ...managerDraft, name: event.target.value });
                    setManagerError(null);
                  }}
                />
              </FormField>

              <FormField label="所属小组" htmlFor="manager-group" hint="留空表示未分组">
                <Select
                  id="manager-group"
                  value={managerDraft.groupId}
                  onChange={(event) => setManagerDraft({ ...managerDraft, groupId: event.target.value })}
                >
                  <option value="">未分组</option>
                  {groups.map((group) => (
                    <option key={group.id} value={group.id}>
                      {group.name}
                      {group.is_active ? "" : "（已停用）"}
                    </option>
                  ))}
                </Select>
              </FormField>

              <FormField
                label="排序"
                htmlFor="manager-sort"
                hint={
                  managerDraft.id === null
                    ? "留空则排在末尾；数字越小越靠前"
                    : "留空则不改动排序；数字越小越靠前"
                }
              >
                <Input
                  id="manager-sort"
                  type="number"
                  value={managerDraft.sortOrder}
                  onChange={(event) => setManagerDraft({ ...managerDraft, sortOrder: event.target.value })}
                />
              </FormField>
            </div>
          ) : null}

          <DialogFooter>
            <Button variant="outline" size="sm" onClick={() => setManagerDraft(null)}>
              取消
            </Button>
            <Button
              size="sm"
              disabled={saveManager.isPending || !managerDraft?.name.trim()}
              onClick={() => managerDraft && saveManager.mutate(managerDraft)}
            >
              {saveManager.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {managerDraft?.id === null ? "创建" : "保存"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}

// ============================================================
// 工作台信息
// ============================================================

/** 对外地址状态的 query key。PUT 直接返回最新状态，写入后 setQueryData 即可，不发多余的 GET。 */
const PUBLIC_URL_QUERY_KEY = ["settings", "public-url"] as const;

/**
 * 工作台信息：目前只有「对外地址」一项。
 *
 * ## 这个地址是干什么的
 *
 * 它会被注入「交给 Agent 的提示词」和采集契约里，采集器 / Agent 也按它回连提交数据。
 * 也就是说 **它写错了，采集侧整体就接不上**，而症状（Agent 连不上、提交失败）
 * 出现在另一个地方，所以这里必须把"当前真正生效的是哪个地址"直接摊开给用户看。
 *
 * ## 为什么是「手动覆盖 + 自动推断」两个值共存
 *
 * 后端的取值优先级是「库里有值 > 按请求推断」，界面**不重算**，只展示 `effective`
 * 与 `source`：
 *
 * - 输入框回显 `override`（而不是 `effective`）。它是"覆盖值"的编辑器，
 *   留空即表示没设过覆盖 —— 若拿 `effective` 回显，推断来的地址就会被显示成
 *   用户设过的值，之后点一下保存就把推断值固化成覆盖值，再也回不到自动推断。
 * - 清空输入框**不**等于清除覆盖（保存按钮会禁用）。清除必须是一次显式动作
 *   （点「恢复自动推断」），否则"选中文本想改一下、没输入完就点了保存"就会
 *   静默把覆盖清掉。
 * - `override` 为空时不显示「恢复自动推断」：一个点了什么也不发生的按钮比没有更糟。
 *
 * ## 关于自动推断
 *
 * 推断出来的主机名取自**浏览器访问本页所用的地址**，协议由反代转发的
 * `X-Forwarded-Proto` 决定。反代没保留 Host / 没开 proxy headers 时它就会错，
 * 所以小字提示里必须把这两点写出来并给出补救方式（就在这里手填）。
 */
function WorkbenchInfoSection() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const publicUrlQuery = useQuery({
    queryKey: PUBLIC_URL_QUERY_KEY,
    queryFn: () => settingsApi.getPublicUrl(),
  });
  const state = publicUrlQuery.data;

  /** 输入框草稿。首次拿到数据时回填一次，之后不再被后台重取覆盖。 */
  const [overrideInput, setOverrideInput] = useState("");
  const [inputReady, setInputReady] = useState(false);
  /** 保存失败的原因，挂在输入框上（红字）。 */
  const [saveError, setSaveError] = useState<string | null>(null);

  // 与「区域设置」同构：只在首次拿到数据时回填草稿。
  // 用一次性标记而不是每次同步数据 —— 否则切窗口回来触发的后台重取
  // 会把用户正在敲的内容冲掉。
  if (state && !inputReady) {
    setOverrideInput(state.override ?? "");
    setInputReady(true);
  }

  const hasOverride = (state?.override ?? null) !== null;
  const trimmed = overrideInput.trim();
  /** 与当前覆盖值相同则没什么可保存的（含"两边都是空"的情况）。 */
  const isDirty = state !== undefined && trimmed !== (state.override ?? "");

  const savePublicUrl = useMutation({
    mutationFn: (value: string | null) => settingsApi.updatePublicUrl(value),
    onSuccess: (next, value) => {
      // PUT 返回的就是最新状态：写回缓存，顺便拿到后端归一化后的值（结尾斜杠已去掉）
      queryClient.setQueryData(PUBLIC_URL_QUERY_KEY, next);
      setOverrideInput(next.override ?? "");
      setSaveError(null);
      // 提示词与契约正文里嵌着这个地址（后端注入），地址变了它们就过期了
      void queryClient.invalidateQueries({ queryKey: ["monitor", "contract"] });
      toast.success(value === null ? "已恢复自动推断" : "对外地址已保存");
    },
    onError: (err, value) => {
      const message = err instanceof ApiError ? err.detail : "保存失败，请重试";
      // 清除覆盖时页面上没有对应的输入框，错误只能进 toast
      if (value === null) toast.error(message);
      else setSaveError(message);
    },
  });

  function handleSave() {
    // 前端先拦一道协议头：后端 400 的提示虽然一样，但没必要白跑一次往返
    if (!/^https?:\/\//i.test(trimmed)) {
      setSaveError("地址必须以 http:// 或 https:// 开头");
      return;
    }
    savePublicUrl.mutate(trimmed);
  }

  async function copyEffective() {
    try {
      await navigator.clipboard.writeText(state?.effective ?? "");
      toast.success("地址已复制到剪贴板");
    } catch {
      // 局域网 http 访问时 navigator.clipboard 会被拒（非安全上下文）——
      // 那是本工作台很常见的部署形态，所以不能让它变成"点了没反应"
      toast.info("浏览器拒绝了剪贴板访问，请手动选中地址复制");
    }
  }

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center gap-2">
        <CardTitle>工作台信息</CardTitle>
        <span className="text-[12px] text-muted-foreground">
          工作台自己的对外地址，供采集器 / Agent 回连使用。只影响别人怎么找到它，不影响本机访问。
        </span>
      </CardHeader>

      <CardContent>
        <section className="rounded-md border border-border">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
            <span className="text-[13px] font-medium">对外地址</span>
            <span className="text-[12px] text-muted-foreground">
              会写进「交给 Agent 的提示词」和采集契约，采集提交也按它来
            </span>
          </div>

          <div className="flex flex-col gap-3 px-3 py-3">
            {publicUrlQuery.isLoading ? (
              <Skeleton className="h-16" />
            ) : publicUrlQuery.isError ? (
              <StateBlock
                className="border-0"
                tone="danger"
                icon={AlertTriangle}
                title="对外地址加载失败"
                description="请稍后重试，或确认后端服务是否正常。"
              />
            ) : (
              <>
                {/* ---------- 当前生效（只读） ---------- */}
                <div className="flex flex-wrap items-center gap-2 rounded-md border border-border/70 bg-muted/20 px-3 py-2">
                  <span className="text-[12px] text-muted-foreground">当前生效</span>
                  <code className="break-all font-mono text-[12.5px] text-foreground">
                    {state?.effective || "（未取到，可在下方手动覆盖）"}
                  </code>
                  <SourceBadge source={state?.source ?? "inferred"} />
                  <Button
                    variant="outline"
                    size="sm"
                    className="ml-auto h-7"
                    onClick={copyEffective}
                    disabled={!state?.effective}
                  >
                    <Copy className="size-3.5" />
                    复制
                  </Button>
                </div>

                {/* ---------- 手动覆盖 ---------- */}
                <FormField
                  label="手动覆盖"
                  htmlFor="public-url-override"
                  className="max-w-xl"
                  error={saveError}
                  hint={
                    hasOverride
                      ? "输入框里是已设的覆盖值。清空后不能保存 —— 要回到自动推断请点下面的「恢复自动推断」。"
                      : "留空则跟随自动推断；填写后点「保存」即生效，结尾的斜杠会自动去掉。"
                  }
                >
                  <Input
                    id="public-url-override"
                    value={overrideInput}
                    placeholder="https://example.com"
                    maxLength={200}
                    spellCheck={false}
                    autoComplete="off"
                    aria-invalid={Boolean(saveError)}
                    onChange={(event) => {
                      setOverrideInput(event.target.value);
                      setSaveError(null);
                    }}
                  />
                </FormField>

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    onClick={handleSave}
                    disabled={savePublicUrl.isPending || !isDirty || trimmed === ""}
                  >
                    {savePublicUrl.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
                    保存
                  </Button>
                  {hasOverride ? (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={savePublicUrl.isPending}
                      onClick={() => savePublicUrl.mutate(null)}
                    >
                      恢复自动推断
                    </Button>
                  ) : null}
                </div>

                {/* ---------- 推断规则与补救方式 ---------- */}
                <p className="text-[12px] leading-relaxed text-muted-foreground">
                  <span className="text-foreground/85">自动推断怎么来的：</span>
                  主机名取自
                  <span className="text-foreground/85">浏览器访问本页所用的地址</span>，
                  协议由反向代理转发的 <code className="font-mono">X-Forwarded-Proto</code> 决定。
                  若推断出来的地址不对（例如反代没保留 Host），就在这里手填一个正确的。
                </p>
              </>
            )}
          </div>
        </section>
      </CardContent>
    </Card>
  );
}

/**
 * 生效地址的来源徽章。
 *
 * 视觉上刻意不对称：**自动推断是默认态**（灰、弱），**手动设置是有人动过的态**（描边、强）。
 * 反过来的话，最常见的推断态会显得像需要处理的问题。
 */
function SourceBadge({ source }: { source: PublicUrlSource }) {
  if (source === "db") {
    return <Badge variant="outline">手动设置</Badge>;
  }
  return <Badge variant="muted">自动推断</Badge>;
}

// ============================================================
// 帮助
// ============================================================

/**
 * 帮助：上线顺序的**只读回顾** + 版本信息 + 一个很轻的重置入口。
 *
 * ## 为什么放在「工作台信息」与「项目池数据」之间
 *
 * 帮助是「看一眼就走」的信息，不是操作；它既不该挤到破坏性的「恢复 JSON」
 * 前面去，也不该被压到最后。夹在两个功能性区块之间正合适 ——
 * 「项目池数据」仍固定在末尾（那条硬约束不因新增区块而变）。
 *
 * ## 为什么默认折叠
 *
 * 上手清单要实时判断六步完成情况：`OnboardingReview` 一挂载就并发 6 个探测请求
 * （见 `content/onboarding.ts`）。对已经把系统配好、只是偶尔进来看看版本的人，
 * 这 6 个请求纯属浪费。所以默认收起，**展开时才挂载**那个子组件 ——
 * 用的是受控 `useState` 而不是 `<details>`：`<details>` 折叠时子节点仍在 DOM 里，
 * 挂载即发请求，满足不了「展开才取数」。
 *
 * ## 关于「重新播放新手引导」
 *
 * 这是给**演示 / 培训 / 新同事**过渡用的，不是日常操作，所以刻意做成一枚
 * 不起眼的文字链接，放在区块最末尾，而不是一个显眼按钮。
 * 点它 → `updateOnboarding(false)` 清掉服务端 `seen_at` → 失效 onboarding 查询
 * → 全局的向导**当场重新弹出**（这正是「重新播放」该有的样子），并提示已重置。
 */
function HelpSection() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [expanded, setExpanded] = useState(false);

  const resetOnboarding = useMutation({
    mutationFn: () => settingsApi.updateOnboarding(false),
    onSuccess: () => {
      // 失效后，全局挂载的 OnboardingWizard 会重新读到 seen_at === null，
      // 于是**当场**重新弹出 —— 这正是「重新播放」该有的样子，不必等下次进入。
      void queryClient.invalidateQueries({ queryKey: ["settings", "onboarding"] });
      toast.info("已重置，向导即将重新显示");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "重置失败，请重试"),
  });

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center gap-2">
        <CardTitle>帮助</CardTitle>
        <span className="text-[12px] text-muted-foreground">
          上线顺序的只读回顾与版本信息。侧栏底部的「?」里也有同样的内容，随手可查。
        </span>
      </CardHeader>

      <CardContent className="flex flex-col gap-3">
        {/* ---------- 上手清单（默认折叠，展开才取数） ---------- */}
        <section className="overflow-hidden rounded-md border border-border">
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((value) => !value)}
            className="flex w-full items-center gap-2 px-3 py-2 text-left transition-colors hover:bg-accent/40"
          >
            <ListChecks className="size-3.5 shrink-0 text-muted-foreground" />
            <span className="text-[13px] font-medium">上手清单</span>
            <span className="text-[12px] text-muted-foreground">
              六步上线顺序，含实时完成状态与「前往」
            </span>
            <ChevronDown
              className={cn(
                "ml-auto size-3.5 shrink-0 text-muted-foreground transition-transform",
                expanded && "rotate-180",
              )}
            />
          </button>
          {expanded ? (
            <div className="border-t border-border px-3 py-3">
              <OnboardingReview />
            </div>
          ) : null}
        </section>

        {/* ---------- 版本 + 上线顺序说明 ---------- */}
        <section className="rounded-md border border-border px-3 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-medium">当前版本</span>
            <code className="font-mono text-[12.5px] text-foreground">v{APP_VERSION}</code>
          </div>
          <p className="mt-1.5 text-[12px] leading-relaxed text-muted-foreground">
            部署时的「上线顺序」与上面的清单一致，其中两步的顺序不能颠倒：
            <span className="text-foreground/85">先导成员名单、再导客户清单</span>
            （客户要关联到客户经理）；
            <span className="text-foreground/85">先建板块、再同步项目池</span>
            （项目要用板块名查 id，否则命中它们的动态会全部「未归类」）。
            其余按「建库 → 起服务」走即可，完整步骤见部署文档
            <code className="font-mono">docs/DEPLOY-GUIDE.md</code> 的「上线步骤」一节。
          </p>
        </section>

        {/* ---------- 很轻的重置入口（演示 / 培训用） ---------- */}
        <button
          type="button"
          disabled={resetOnboarding.isPending}
          onClick={() => resetOnboarding.mutate()}
          className="self-start text-[12px] text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline disabled:pointer-events-none disabled:opacity-50"
        >
          重新播放新手引导
        </button>
      </CardContent>
    </Card>
  );
}

// ============================================================
// 项目池数据
// ============================================================

/**
 * 项目池数据：区域设置 + 整池备份 / 恢复。
 *
 * 这三件事都**不属于日常动作**，因此从项目池页头的工具栏搬到这里：
 *
 * 1. **区域设置**（片区名 + 街道白名单）是采集侧 / Agent 匹配的参考数据 ——
 *    它决定「哪些动态算本片区」，改一次管很久，不是每天要点的东西。
 * 2. **备份 / 恢复**是**整池操作**且恢复带破坏性（清单外的项目会被停用、区域被覆盖），
 *    低频、危险，必须和每天都在点的「下载模板 / 导入 CSV / 新增项目」分开。
 *
 * 恢复走「本地校验 → 二次确认 → 发请求」：解析出的 `projects` 不是数组就地在本地拦下，
 * 不发出一个必然 422 的请求；确认框里写清后果（停用而非删除、不可撤销、建议先备份），
 * 并在视觉上单独成组、与安全的「备份」按钮区分开。
 */
function ProjectPoolDataSection() {
  const queryClient = useQueryClient();
  const toast = useToast();

  // ---------- 区域设置 ----------
  const regionQuery = useQuery({
    queryKey: ["monitor", "region"],
    queryFn: () => monitorApi.getRegion(),
  });
  const [regionName, setRegionName] = useState("");
  const [regionStreets, setRegionStreets] = useState("");
  const [regionLoaded, setRegionLoaded] = useState(false);

  if (regionQuery.data && !regionLoaded) {
    setRegionName(regionQuery.data.name);
    setRegionStreets((regionQuery.data.streets ?? []).join("、"));
    setRegionLoaded(true);
  }

  const saveRegion = useMutation({
    mutationFn: (input: { name: string; streets: string[] }) => monitorApi.updateRegion(input),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["monitor", "region"] });
      toast.success("区域设置已更新");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "保存失败，请重试"),
  });

  function handleSaveRegion() {
    if (!regionName.trim()) {
      toast.error("区域名称不能为空");
      return;
    }
    const streets = regionStreets
      .split(/[、,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
    saveRegion.mutate({ name: regionName.trim(), streets });
  }

  // ---------- 备份 / 恢复 ----------
  const restoreFileRef = useRef<HTMLInputElement>(null);
  /** 已解析、等待二次确认的备份体。非空即弹确认框（确认前不发请求）。 */
  const [pendingRestore, setPendingRestore] = useState<ProjectBackup | null>(null);
  /** 上一次恢复的结果，留在区块里可见（toast 会消失，结果不该跟着消失）。 */
  const [restoreResult, setRestoreResult] = useState<ProjectRestoreResult | null>(null);

  const backupMutation = useMutation({
    mutationFn: () => monitorApi.backupProjects(),
    onSuccess: () => toast.success("备份已下载"),
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "备份失败，请重试"),
  });

  const restoreMutation = useMutation({
    mutationFn: (payload: ProjectBackup) => monitorApi.restoreProjects(payload),
    onSuccess: (result) => {
      setPendingRestore(null);
      setRestoreResult(result);
      void queryClient.invalidateQueries({ queryKey: ["monitor", "projects"] });
      void queryClient.invalidateQueries({ queryKey: ["monitor", "region"] });
      toast.success("恢复完成");
    },
    // 失败时保留确认框：用户可以直接重试，不必重新选一次文件
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "恢复失败，请重试"),
  });

  /**
   * 选中 JSON 备份文件 → 解析 → **只做校验，不发请求**，把结果交给确认框。
   *
   * `projects` 必须是数组：这份文件由「备份 JSON」导出，结构不对基本就是选错了文件，
   * 与其发一个必然 422 的请求，不如在本地就说清楚。
   */
  function handleRestoreFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = ""; // 允许重复选择同一个文件
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const payload = JSON.parse(reader.result as string) as ProjectBackup;
        if (!payload || !Array.isArray(payload.projects)) throw new Error("invalid");
        setPendingRestore(payload);
      } catch {
        toast.error("JSON 解析失败：请选择「备份 JSON」导出的文件");
      }
    };
    reader.onerror = () => toast.error("读取文件失败，请重试");
    reader.readAsText(file);
  }

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center gap-2">
        <CardTitle>项目池数据</CardTitle>
        <span className="text-[12px] text-muted-foreground">
          区域设置供采集侧 / Agent 匹配参考；备份 / 恢复是整池操作，恢复会覆盖现有数据，慎用。
        </span>
      </CardHeader>

      <CardContent className="flex flex-col gap-3">
        {/* ---------- 区域设置 ---------- */}
        <section className="rounded-md border border-border">
          <div className="flex items-center gap-2 border-b border-border px-3 py-2">
            <span className="text-[13px] font-medium">区域设置</span>
            <span className="text-[12px] text-muted-foreground">
              片区名 + 街道白名单，供采集侧 / Agent 匹配参考
            </span>
          </div>

          <div className="flex flex-col gap-3 px-3 py-3">
            {regionQuery.isLoading ? (
              <Skeleton className="h-16" />
            ) : regionQuery.isError ? (
              <StateBlock
                className="border-0"
                tone="danger"
                icon={AlertTriangle}
                title="区域设置加载失败"
                description="请稍后重试，或确认后端服务是否正常。"
              />
            ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                <FormField label="区域名称" htmlFor="region-name" required hint="例如：××片区（对外称呼）">
                  <Input
                    id="region-name"
                    value={regionName}
                    maxLength={50}
                    onChange={(event) => setRegionName(event.target.value)}
                  />
                </FormField>
                <FormField
                  label="街道白名单"
                  htmlFor="region-streets"
                  hint="多值，用顿号 / 逗号分隔；留空表示不限制街道"
                >
                  <Input
                    id="region-streets"
                    value={regionStreets}
                    onChange={(event) => setRegionStreets(event.target.value)}
                    placeholder="如：XX街道、XX片区"
                  />
                </FormField>
              </div>
            )}

            <div>
              <Button
                size="sm"
                onClick={handleSaveRegion}
                disabled={saveRegion.isPending || regionQuery.isLoading || regionQuery.isError}
              >
                {saveRegion.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
                保存区域设置
              </Button>
            </div>
          </div>
        </section>

        {/* ---------- 备份 / 恢复 ---------- */}
        <section className="overflow-hidden rounded-md border border-border">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
            <span className="text-[13px] font-medium">备份 / 恢复</span>
            <span className="text-[12px] text-muted-foreground">整池替换，慎用</span>
          </div>

          <div className="flex flex-col gap-3 px-3 py-3">
            {/* 安全动作：下载整池快照 */}
            <div className="flex flex-wrap items-center gap-3">
              <Button
                size="sm"
                variant="outline"
                onClick={() => backupMutation.mutate()}
                disabled={backupMutation.isPending}
              >
                {backupMutation.isPending ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Download className="size-3.5" />
                )}
                备份 JSON
              </Button>
              <span className="text-[12px] text-muted-foreground">
                下载整个项目池快照（含区域名称与街道白名单），用于留档或迁移到别的环境。
              </span>
            </div>

            {/* 危险动作：单独成组、描边区分，不与上面的下载混排 */}
            <div className="flex flex-col gap-2 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  size="sm"
                  variant="outline"
                  className="border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive"
                  onClick={() => restoreFileRef.current?.click()}
                  disabled={restoreMutation.isPending}
                >
                  {restoreMutation.isPending ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <Upload className="size-3.5" />
                  )}
                  恢复 JSON…
                </Button>
                <span className="text-[12px] font-medium text-destructive">整池替换，不可撤销</span>
              </div>
              <p className="text-[12px] leading-relaxed text-muted-foreground">
                用备份文件覆盖当前项目池：清单内的项目新建 / 更新，
                <span className="text-foreground/85">清单外的项目会被「停用」（不删除，历史记录仍指向它们）</span>，
                区域名称与街道白名单一并覆盖。建议先「备份 JSON」留一份现状。
              </p>
              {restoreResult ? (
                <p className="text-[12px] leading-snug text-foreground/85">
                  上次恢复结果：新增 <span className="tabular-nums">{restoreResult.created}</span> / 更新{" "}
                  <span className="tabular-nums">{restoreResult.updated}</span> / 停用{" "}
                  <span className="tabular-nums">{restoreResult.deactivated}</span>
                  {restoreResult.backfilled_events > 0 ? (
                    <>
                      {" "}
                      / 回填事件 <span className="tabular-nums">{restoreResult.backfilled_events}</span>
                    </>
                  ) : null}
                </p>
              ) : null}
            </div>

            <input
              ref={restoreFileRef}
              type="file"
              accept=".json,application/json"
              className="hidden"
              onChange={handleRestoreFile}
            />
          </div>
        </section>
      </CardContent>

      {/* 恢复的二次确认：确认前不发请求，先把后果说清 */}
      <ConfirmDialog
        open={pendingRestore !== null}
        onOpenChange={(open) => {
          if (!open) setPendingRestore(null);
        }}
        tone="destructive"
        title="恢复 JSON 备份（全量替换）"
        description={
          pendingRestore
            ? `将用该备份覆盖当前项目池：文件里的 ${pendingRestore.projects.length} 个项目会被新建或更新，清单之外的项目会被「停用」（不删除，历史事件仍指向它们），区域名称与街道白名单也会一并覆盖。此操作不可撤销 —— 建议先「备份 JSON」留一份现状。`
            : ""
        }
        confirmLabel="确认恢复"
        pending={restoreMutation.isPending}
        onConfirm={() => pendingRestore && restoreMutation.mutate(pendingRestore)}
      />
    </Card>
  );
}

/** 状态单元格：启用是常规态（灰字），停用才需要显式标记。 */
function StatusCell({ isActive }: { isActive: boolean }) {
  if (isActive) return <span className="text-[12px] text-muted-foreground">启用</span>;
  return (
    <Badge variant="outline" className="border-border bg-muted text-muted-foreground">
      已停用
    </Badge>
  );
}

/** 行内操作：编辑 + 停用/启用。两者都是低频动作，用图标按钮保持紧凑。 */
function RowActions({
  isActive,
  pending,
  onEdit,
  onToggle,
}: {
  isActive: boolean;
  pending: boolean;
  onEdit: () => void;
  onToggle: () => void;
}) {
  return (
    <div className="flex items-center gap-1">
      <button
        type="button"
        className="text-muted-foreground transition-colors hover:text-primary"
        title="编辑"
        onClick={onEdit}
      >
        <Pencil className="size-3.5" />
      </button>
      <button
        type="button"
        className={cn(
          "text-muted-foreground transition-colors",
          isActive ? "hover:text-destructive" : "hover:text-primary",
        )}
        title={isActive ? "停用" : "启用"}
        disabled={pending}
        onClick={onToggle}
      >
        {isActive ? <Power className="size-3.5" /> : <RotateCcw className="size-3.5" />}
      </button>
    </div>
  );
}


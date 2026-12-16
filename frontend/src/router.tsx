import { Navigate, Route, Routes } from "react-router-dom";

import { AppLayout } from "@/components/layout/AppLayout";
import { RequireAuth } from "@/features/auth/RequireAuth";
import { LoginPage } from "@/pages/LoginPage";
import { NotFoundPage } from "@/pages/NotFoundPage";

import { DashboardPage } from "@/pages/DashboardPage";
import { CustomerDetailPage } from "@/pages/customers/CustomerDetailPage";
import { CustomerFormPage } from "@/pages/customers/CustomerFormPage";
import { CustomersPage } from "@/pages/customers/CustomersPage";
import { ContractsPage } from "@/pages/contracts/ContractsPage";
import { FollowUpFormPage } from "@/pages/followUps/FollowUpFormPage";
import { FollowUpsPage } from "@/pages/followUps/FollowUpsPage";
import { MonitorDashboardPage } from "@/pages/monitor/MonitorDashboardPage";
import { MonitorProjectsPage } from "@/pages/monitor/MonitorProjectsPage";
import { MonitorStatusPage } from "@/pages/monitor/MonitorStatusPage";
import { OpportunitiesBoardPage } from "@/pages/opportunities/OpportunitiesBoardPage";
import { OpportunitiesListPage } from "@/pages/opportunities/OpportunitiesListPage";
import { OpportunityDetailPage } from "@/pages/opportunities/OpportunityDetailPage";
import { OpportunityFormPage } from "@/pages/opportunities/OpportunityFormPage";
import { ScoreEntryPage } from "@/pages/scores/ScoreEntryPage";
import { ScoreHistoryPage } from "@/pages/scores/ScoreHistoryPage";
import { ScoreOverviewPage } from "@/pages/scores/ScoreOverviewPage";
import { ScoreTargetsPage } from "@/pages/scores/ScoreTargetsPage";
import { ScoreTrendPage } from "@/pages/scores/ScoreTrendPage";
import { SectorsPage } from "@/pages/sectors/SectorsPage";
import { SettingsPage } from "@/pages/settings/SettingsPage";
import { VisitDetailPage } from "@/pages/visits/VisitDetailPage";
import { VisitFormPage } from "@/pages/visits/VisitFormPage";
import { VisitsPage } from "@/pages/visits/VisitsPage";

/**
 * 路由表 —— 与 `docs/PRD/system-overview.md` §3 一一对应。
 *
 * 每个导航入口都已落地为真实页面（不再有占位页）：V0.3 起「系统设置」承载
 * 组织维护等配置项，由 `pages/settings/SettingsPage.tsx` 渲染。追加新的设置项
 * 应往该页面里加区块，**不要动导航与路由层级**。
 *
 * 关于子路由的先后顺序：`create` / `list` 与 `:id` 同为单段路径，React Router 会按
 * 「静态段优先于动态段」自行排序，**不依赖书写顺序**。所以 `/opportunities/list`
 * 与 `/opportunities/create` 不会被 `/opportunities/:id` 抢走，都可以放心写。
 */

export function AppRoutes() {
  return (
    <Routes>
      {/* 唯一免认证页面 */}
      <Route path="/login" element={<LoginPage />} />

      {/* 需要登录的全部页面：共用 AppLayout，由 RequireAuth 统一守卫 */}
      <Route
        element={
          <RequireAuth>
            <AppLayout />
          </RequireAuth>
        }
      >
        {/*
          落地页是「片区动态」而非「今日待跟进」（system-overview §3.1）。
          依据实际生产节奏：团队晨会第一件事是掌握片区整体动态，个人跟进在其后。
          `/` 保留为**重定向**而不是直接渲染看板：老书签与口头传的地址都指向 `/`，
          直接渲染会让"首页"和"/monitor"变成两个内容相同却各自独立的地址。
        */}
        <Route index element={<Navigate to="/monitor" replace />} />

        {/*
          走访跟进（合并模块，radar-restructure §2.2 / §4.1）。
          三个视图各占一条路由，共用 `OutreachViewTabs` 外壳，导航只有「走访跟进」一个入口：
          - `/follow-ups`       跟进事项（默认视图）
          - `/follow-ups/today` 今日待跟进（原独立首页，并入本模块）
          - `/visits`           走访记录（来源视图）
          三个视图合起来由 navigation.ts 里同一个 NavItem 承载（`activeFor: ["/visits"]`）。
        */}
        <Route path="follow-ups" element={<FollowUpsPage />} />
        <Route path="follow-ups/today" element={<DashboardPage />} />
        <Route path="follow-ups/create" element={<FollowUpFormPage />} />
        <Route path="follow-ups/:id/edit" element={<FollowUpFormPage />} />

        {/* 走访记录：走访详情/新建/编辑继续住在这里，深链不断 */}
        <Route path="visits" element={<VisitsPage />} />
        <Route path="visits/create" element={<VisitFormPage />} />
        <Route path="visits/:id" element={<VisitDetailPage />} />
        <Route path="visits/:id/edit" element={<VisitFormPage />} />

        {/* 旧路径兜底：/today 不再是独立页面，重定向到合并模块的当日切片（老书签不 404） */}
        <Route path="today" element={<Navigate to="/follow-ups/today" replace />} />

        {/*
          客户管理（原「主要客户」，再往前是「客户主数据」）。`unclassified` 必须排在 `:id` 之前书写虽非必需
          （React Router 按静态优先排序），但放在一起更便于阅读对照。
          「未归类」不是独立页面，而是列表页的一种视图模式 —— 两者共用同一个组件，
          因为除了筛选条件之外两者的表格、分页、批量操作完全一致。
        */}
        <Route path="customers" element={<CustomersPage />} />
        <Route path="customers/unclassified" element={<CustomersPage mode="unclassified" />} />
        <Route path="customers/create" element={<CustomerFormPage />} />
        <Route path="customers/:id" element={<CustomerDetailPage />} />
        <Route path="customers/:id/edit" element={<CustomerFormPage />} />

        {/* 板块管理（经营支撑档）。每个板块卡片可进入该板块的「客户管理」支撑视图 */}
        <Route path="sectors" element={<SectorsPage />} />

        {/*
          商机（M3）。看板是默认视图，列表是另一个路由 ——
          这样列表视图的地址可以直接发给同事（PRD §3.1 把两者定义为两个页面）。
        */}
        <Route path="opportunities" element={<OpportunitiesBoardPage />} />
        <Route path="opportunities/list" element={<OpportunitiesListPage />} />
        <Route path="opportunities/create" element={<OpportunityFormPage />} />
        <Route path="opportunities/:id" element={<OpportunityDetailPage />} />
        <Route path="opportunities/:id/edit" element={<OpportunityFormPage />} />

        {/*
          存量合同（M6）：原一级入口 `/contracts` 已并入片区动态看板模块，
          规范路径为 `/monitor/contracts`（见下方 monitor 路由段）。
          `/contracts` 保留为**重定向**，老书签与口头传的地址不 404。
        */}
        <Route path="contracts" element={<Navigate to="/monitor/contracts" replace />} />

        {/* 片区动态（M4）—— V1.8 合并：/monitor/events 重定向至 /monitor */}
        <Route path="monitor" element={<MonitorDashboardPage />} />
        <Route path="monitor/events" element={<Navigate to="/monitor" replace />} />
        <Route path="monitor/projects" element={<MonitorProjectsPage />} />
        {/* 存量合同台账：到期提醒的基准，renewal 事件在看板「合同到期」分组呈现 */}
        <Route path="monitor/contracts" element={<ContractsPage />} />
        <Route path="monitor/status" element={<MonitorStatusPage />} />

        {/* 积分跟进（M5）。小组榜为派生数据，故只有个人录入页，没有范围切换 */}
        <Route path="scores" element={<ScoreOverviewPage />} />
        <Route path="scores/entry" element={<ScoreEntryPage />} />
        <Route path="scores/trend" element={<ScoreTrendPage />} />
        <Route path="scores/targets" element={<ScoreTargetsPage />} />
        <Route path="scores/history" element={<ScoreHistoryPage />} />

        {/*
          系统设置（三档 · 经营支撑）。当前内容为「组织维护」（小组 / 客户经理）。
          页面组件内按区块扩展，路由与导航保持不变。
        */}
        <Route path="settings" element={<SettingsPage />} />

        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}

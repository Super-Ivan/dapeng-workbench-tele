import { useState } from "react";
import { Copy, Info, Sparkles } from "lucide-react";

import type { IngestContract } from "@/api/monitor";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/toast";

/**
 * 片区动态看板的空状态（ADR-008）。
 *
 * ## 它只做一件事：把「怎么把数据接进来」说清楚
 *
 * 工作台的定位是「契约定义者 + 纯展示框架」—— 它**不做采集**。
 * 于是新部署者打开看板看到空白时，需要的是"怎么让它有数据"的完整答案。
 *
 * ## 三条刻意的约束（都来自真实反馈）
 *
 * 1. **只给一个入口**。早先这里有三个并列选项（让 Agent 跑 / 用现成参考实现 / 自己写），
 *    实际是把"选择权"推给了使用者，而使用者此时并不知道该怎么选。
 *    现在只有一条路：**把这段提示词发给你的 Agent**。
 *
 * 2. **不规定"采集什么"**。采哪些片区、关注哪些信息、盯哪些客户 ——
 *    那是**使用方与 Agent 对话时要确认的事**。提示词的第一步就是"先跟用户确认"，
 *    工作台一个字都不预设（写死一份清单的话，换个片区就全错）。
 *    所以这里也不显示"当前片区"之类的信息。
 *
 * 3. **内容全部来自 `GET /api/monitor/contract`**，不硬编码。
 *    硬编码的问题不在于麻烦，而在于**过期是静默的**：契约加个字段、
 *    这里的说明没跟上，没人会报错 —— 直到有人照着它写采集器才发现对不上。
 *
 * ## 结构
 *
 * 提示词**默认展开**（它是要被复制走的核心内容，藏起来就失去了意义）；
 * 契约细节（字段表 / 枚举 / 纪律）折叠在下面，需要时再看。
 */
export function MonitorEmptyGuide({ contract }: { contract: IngestContract | undefined }) {
  const toast = useToast();
  const [showContract, setShowContract] = useState(false);

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`${label}已复制到剪贴板`);
    } catch {
      // `navigator.clipboard` 只在安全上下文可用（HTTPS 或 localhost）。
      // 局域网用 http://192.168.x.x 访问时它会失败 —— 那是很常见的部署形态，
      // 所以不能让"复制"变成一个点了没反应的按钮。
      toast.info("浏览器拒绝了剪贴板访问，请手动选中下方文本复制");
    }
  }

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-4">
      {/* ---------- 为什么是空的 ---------- */}
      <div className="flex items-start gap-2 rounded-md border border-dashed border-border bg-muted/20 px-4 py-3">
        <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          <p className="text-[13px] font-medium">这里还没有任何片区动态</p>
          <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">
            工作台只做三件事：<span className="text-foreground/80">定义契约、接收数据、展示结果</span>
            —— 它不抓取任何数据。
            <br />
            数据由外部的采集器或 AI 助手负责采集并提交。还没人提交过，所以这里是空的，
            <span className="text-foreground/80">这不是故障</span>。
          </p>
        </div>
      </div>

      {/* ---------- 唯一的入口：把提示词发给 Agent ---------- */}
      <div className="rounded-md border border-primary/30 bg-background">
        <div className="flex items-center gap-2 border-b border-border/70 px-3 py-2.5">
          <Sparkles className="size-4 shrink-0 text-primary" />
          <span className="min-w-0 flex-1">
            <span className="block text-[13px] font-medium">把下面这段提示词发给你的 AI 助手</span>
            <span className="mt-0.5 block text-[12px] text-muted-foreground">
              Agent 会先跟你确认要采集什么，再实现或改造采集器，按契约提交
            </span>
          </span>
        </div>

        <div className="flex flex-col gap-3 px-3 py-3">
          <ol className="flex flex-col gap-1 text-[12.5px] leading-relaxed text-muted-foreground">
            <li>
              <span className="mr-1.5 text-muted-foreground">1.</span>
              复制下方提示词
            </li>
            <li>
              <span className="mr-1.5 text-muted-foreground">2.</span>
              发给你常用的 AI 助手（TeleAgent、WorkBuddy 等，只要它能联网搜索、能写文件或脚本）
            </li>
            <li>
              <span className="mr-1.5 text-muted-foreground">3.</span>
              它会先问你"要采集哪些区域、关注什么信息"，确认后动手 —— 之后数据就会出现在看板
            </li>
          </ol>

          {contract ? (
            <div className="rounded-md border border-border">
              <div className="flex flex-wrap items-center gap-2 border-b border-border/70 px-2.5 py-1.5">
                <span className="text-[12.5px] font-medium">交给 Agent 的提示词</span>
                <span className="text-[11.5px] text-muted-foreground">
                  已带上本工作台的地址，直接发即可
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  className="ml-auto h-7"
                  onClick={() => copyText(contract.agent_prompt, "提示词")}
                >
                  <Copy className="size-3.5" />
                  复制
                </Button>
              </div>
              {/*
                用 <pre> 而非只给复制按钮：局域网 http 访问时 `navigator.clipboard` 可能被拒，
                那时用户必须能手动选中文本 —— 只剩一个点不动的按钮是最糟的形态。
              */}
              <pre className="max-h-[340px] overflow-auto px-2.5 py-2 text-[11.5px] leading-relaxed text-foreground/85">
                {contract.agent_prompt}
              </pre>
            </div>
          ) : (
            <p className="text-[12.5px] text-muted-foreground">正在载入提示词…</p>
          )}

          {/* ---------- 契约细节（折叠） ---------- */}
          {contract ? (
            <div className="rounded-md border border-border">
              <button
                type="button"
                onClick={() => setShowContract((value) => !value)}
                aria-expanded={showContract}
                className="flex w-full items-center gap-2 px-2.5 py-2 text-left transition-colors hover:bg-accent/40"
              >
                <span className="min-w-0 flex-1">
                  <span className="block text-[12.5px] font-medium">
                    契约规范（Agent 也需要，想自己看就看这里）
                  </span>
                  <span className="mt-0.5 block text-[11.5px] text-muted-foreground">
                    接口 / 字段表 / 枚举 / 纪律 —— 由代码生成，不会与实现不一致
                  </span>
                </span>
                <span className="shrink-0 text-[11.5px] text-muted-foreground">
                  {showContract ? "收起" : "展开"}
                </span>
              </button>
              {showContract ? (
                <div className="border-t border-border/70 px-3 py-3">
                  <ContractDetails contract={contract} onCopy={copyText} />
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/**
 * 把说明文本里的 `**强调**` 渲染成较粗的字重。
 *
 * 后端那些说明（字段注解、纪律、接口用途）用 `**` 标了重点，但这里是纯文本渲染 ——
 * 不处理的话界面上会显示成字面星号。
 *
 * **不用 `dangerouslySetInnerHTML`**：内容虽然都来自后端常量，但用 React 元素
 * 拼装没有任何 XSS 面，也就没有"哪天内容变成用户输入"的隐患。
 */
function RichText({ text }: { text: string }) {
  // split 带捕获组时，偶数位是普通文本、奇数位是被 ** 包住的内容
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return (
    <>
      {parts.map((part, index) =>
        index % 2 === 1 ? (
          <span key={index} className="font-medium text-foreground/90">
            {part}
          </span>
        ) : (
          <span key={index}>{part}</span>
        ),
      )}
    </>
  );
}

/** 一段带复制按钮的代码块。 */
function CopyableCode({
  code,
  label,
  onCopy,
}: {
  code: string;
  label: string;
  onCopy: (text: string, label: string) => void;
}) {
  return (
    <div className="rounded-md border border-border">
      <div className="flex items-center gap-2 border-b border-border/70 px-2.5 py-1.5">
        <span className="text-[12px] font-medium">{label}</span>
        <Button
          variant="outline"
          size="sm"
          className="ml-auto h-7"
          onClick={() => onCopy(code, label)}
        >
          <Copy className="size-3.5" />
          复制
        </Button>
      </div>
      <pre className="max-h-64 overflow-auto px-2.5 py-2 text-[11.5px] leading-relaxed">{code}</pre>
    </div>
  );
}

/** 契约规范详情：接口、字段、枚举、纪律。 */
function ContractDetails({
  contract,
  onCopy,
}: {
  contract: IngestContract;
  onCopy: (text: string, label: string) => void;
}) {
  const eventFields = contract.models.event ?? [];
  const requiredCount = eventFields.filter((field) => field.required).length;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
        <span>
          契约版本 <span className="font-medium text-foreground">{contract.contract_version}</span>
        </span>
        <span className="text-border">|</span>
        <span>
          事件字段 {eventFields.length} 个（{requiredCount} 必填）
        </span>
      </div>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">调用时序</h4>
        <ol className="flex flex-col gap-1">
          {contract.flow.map((step, index) => (
            <li key={step} className="flex gap-2 text-[11.5px] leading-relaxed">
              <span className="shrink-0 text-muted-foreground">{index + 1}.</span>
              <span className="min-w-0 text-foreground/85">
                <RichText text={step} />
              </span>
            </li>
          ))}
        </ol>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">接口</h4>
        <div className="overflow-x-auto">
          <table className="w-max min-w-full text-[11.5px]">
            <thead>
              <tr className="border-b border-border text-left text-muted-foreground">
                <th className="px-2 py-1 font-normal">方法</th>
                <th className="px-2 py-1 font-normal">路径</th>
                <th className="px-2 py-1 font-normal">作用</th>
              </tr>
            </thead>
            <tbody>
              {contract.endpoints.map((endpoint) => (
                <tr key={endpoint.path} className="border-b border-border/50 last:border-0">
                  <td className="whitespace-nowrap px-2 py-1 font-medium">{endpoint.method}</td>
                  <td className="whitespace-nowrap px-2 py-1 font-mono">{endpoint.path}</td>
                  <td className="min-w-[220px] px-2 py-1 text-muted-foreground">
                    <RichText text={endpoint.purpose} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">
          事件字段
          <span className="ml-1.5 font-normal text-muted-foreground">（从代码生成）</span>
        </h4>
        <div className="max-h-72 overflow-auto rounded-sm border border-border">
          <table className="w-max min-w-full text-[11.5px]">
            <thead className="sticky top-0 bg-background">
              <tr className="border-b border-border text-left text-muted-foreground">
                <th className="px-2 py-1 font-normal">字段</th>
                <th className="px-2 py-1 font-normal">必填</th>
                <th className="px-2 py-1 font-normal">谁负责</th>
                <th className="px-2 py-1 font-normal">说明</th>
              </tr>
            </thead>
            <tbody>
              {eventFields.map((field) => (
                <tr key={field.name} className="border-b border-border/50 align-top last:border-0">
                  <td className="whitespace-nowrap px-2 py-1 font-mono">{field.name}</td>
                  <td className="whitespace-nowrap px-2 py-1">
                    {field.required ? (
                      <span className="text-primary">必填</span>
                    ) : (
                      <span className="text-muted-foreground">可选</span>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-2 py-1 text-muted-foreground">{field.owner}</td>
                  <td className="min-w-[260px] px-2 py-1 text-muted-foreground">
                    <RichText text={field.note ?? field.description ?? "—"} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">
          枚举取值
          <span className="ml-1.5 font-normal text-muted-foreground">
            （标「由采集侧决定」的不预设 —— 那是你那边的事）
          </span>
        </h4>
        <dl className="flex flex-col gap-2">
          {Object.entries(contract.enums).map(([key, item]) => (
            <div key={key} className="flex flex-wrap items-baseline gap-x-2 text-[11.5px]">
              <dt className="shrink-0 font-mono text-foreground/85">{key}</dt>
              <dd className="min-w-0 flex-1 text-muted-foreground">
                {item.values ? (
                  <>
                    <span className="font-mono">{item.values.join(" / ")}</span>
                    {item.degrade_to ? (
                      <span className="ml-1.5">
                        （未知值 → <span className="font-mono">{item.degrade_to}</span>）
                      </span>
                    ) : (
                      <span className="ml-1.5">（未知值原样保留）</span>
                    )}
                  </>
                ) : (
                  <span className="text-foreground/70">
                    <RichText text={item.note} />
                  </span>
                )}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">必须遵守的纪律</h4>
        <ul className="flex flex-col gap-1.5">
          {contract.disciplines.map((item) => (
            <li key={item.title} className="text-[11.5px] leading-relaxed">
              <span className="font-medium text-foreground/90">{item.title}</span>
              <span className="text-muted-foreground">
                {" —— "}
                <RichText text={item.detail} />
              </span>
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">
          由工作台计算的字段
          <span className="ml-1.5 font-normal text-muted-foreground">（这些不用你上报）</span>
        </h4>
        <ul className="flex flex-col gap-1">
          {contract.computed_by_workbench.map((item) => (
            <li key={item.field} className="text-[11.5px] leading-relaxed text-muted-foreground">
              <span className="font-mono text-foreground/85">{item.field}</span>
              {" —— "}
              <RichText text={item.note} />
            </li>
          ))}
        </ul>
      </section>

      <CopyableCode
        code={JSON.stringify(contract.example_events, null, 2)}
        label="可直接照抄的请求体"
        onCopy={onCopy}
      />

      {/*
        指向**完整规范**的可点击地址。
        为什么不给仓库里的文件路径：路径在容器部署（镜像不带 docs/）、
        采集器单独搬走、Agent 在另一台机器时都够不到 —— 而工作台地址是唯一
        保证可达的（采集方本来就必须连上它才能提交数据）。后端已经把地址算好了，
        这里直接用，不在前端拼。

        用 contract_human 而不是 contract：前者是会话可达的，后者要求 INGEST 令牌，
        当前页面的人点开会 403。
      */}
      {contract.docs?.contract_human ? (
        <p className="text-[11.5px] leading-relaxed text-muted-foreground">
          完整规范（含字段长度、错误码、可运行示例）：
          <a
            href={contract.docs.contract_human}
            target="_blank"
            rel="noopener noreferrer"
            className="ml-1 text-primary underline underline-offset-2 hover:no-underline"
          >
            在浏览器中打开
          </a>
        </p>
      ) : null}
    </div>
  );
}

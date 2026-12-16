import { useMutation } from "@tanstack/react-query";
import { FileDown, FileUp, Layers, Loader2, UserX } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import {
  CUSTOMER_CSV_COLUMNS,
  CUSTOMER_CSV_MULTI_SEPARATOR,
  customerApi,
  type CustomerImportResult,
} from "@/api/customers";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * 客户 CSV 导入对话框。
 *
 * 形态与存量合同页 / 项目池页的导入对话框一致：选文件 → 上传 → 结果面板
 * （新建 / 更新 / 跳过 / 失败 四个计数 + 逐行错误）。
 *
 * 与另外两处相比，客户这里多两块**必看的补录提示**：
 * 未匹配的板块名与客户经理姓名。它们不是"部分成功里的边角" —— 板块与客户经理
 * 都是客户归属的组成部分，解析不到就该行整行失败；把名单单独列出来并给出
 * 去「板块管理 / 系统设置 → 组织维护」补录的入口，用户才能当场把坑填上再重导。
 *
 * 结果留在对话框里展示、不整批回滚：部分成功本来就是导入的合法结果。
 */
export function CustomerImportDialog({
  open,
  onOpenChange,
  onImported,
  onDownloadTemplate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 导入成功（哪怕有失败行）后回调，由页面失效相关查询。 */
  onImported: () => void;
  /** 转调页头的「下载模板」，避免对话框里再持有一份 mutation。 */
  onDownloadTemplate: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<CustomerImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const importMutation = useMutation({
    mutationFn: (csv: File) => customerApi.importCsv(csv),
    onSuccess: (data) => {
      setResult(data);
      setError(null);
      onImported();
    },
    onError: (err) => setError(err instanceof ApiError ? err.detail : "导入失败，请稍后重试"),
  });

  function close() {
    onOpenChange(false);
    setFile(null);
    setResult(null);
    setError(null);
    importMutation.reset();
  }

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? onOpenChange(true) : close())}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>导入客户 CSV</DialogTitle>
          <DialogDescription>
            幂等导入：相同直营码视为同一个客户，只更新非空字段（空单元格不覆盖既有值），不会重复建行；
            某一行出错只报该行，其余行照常入库。
          </DialogDescription>
        </DialogHeader>

        {result ? (
          <div className="flex flex-col gap-3">
            <div className="grid grid-cols-4 gap-2 text-center">
              <div className="rounded-md border border-primary/30 bg-primary/5 px-2 py-2">
                <p className="text-lg font-semibold tabular-nums text-primary">{result.created}</p>
                <p className="text-[12px] text-muted-foreground">新建</p>
              </div>
              <div className="rounded-md border border-border bg-secondary/50 px-2 py-2">
                <p className="text-lg font-semibold tabular-nums text-secondary-foreground">
                  {result.updated}
                </p>
                <p className="text-[12px] text-muted-foreground">更新</p>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2 py-2">
                <p className="text-lg font-semibold tabular-nums text-muted-foreground">{result.skipped}</p>
                <p className="text-[12px] text-muted-foreground">跳过</p>
              </div>
              <div
                className={cn(
                  "rounded-md border px-2 py-2",
                  result.failed > 0 ? "border-destructive/30 bg-destructive/5" : "border-border bg-muted/40",
                )}
              >
                <p
                  className={cn(
                    "text-lg font-semibold tabular-nums",
                    result.failed > 0 ? "text-destructive" : "text-muted-foreground",
                  )}
                >
                  {result.failed}
                </p>
                <p className="text-[12px] text-muted-foreground">失败</p>
              </div>
            </div>

            {result.unmatched_sectors.length > 0 ? (
              <div className="flex items-start gap-2 rounded-md border border-primary/25 bg-secondary/50 px-3 py-2 text-[12.5px] leading-relaxed text-secondary-foreground">
                <Layers className="mt-0.5 size-3.5 shrink-0" />
                <p>
                  以下板块在系统中不存在，相关行已失败：
                  <span className="font-medium">{result.unmatched_sectors.join("、")}</span>。
                  请先到{" "}
                  <Link to="/sectors" className="font-medium underline underline-offset-2">
                    板块管理
                  </Link>{" "}
                  创建或启用同名板块，再重新导入这些行。
                </p>
              </div>
            ) : null}

            {result.unmatched_managers.length > 0 ? (
              <div className="flex items-start gap-2 rounded-md border border-primary/25 bg-secondary/50 px-3 py-2 text-[12.5px] leading-relaxed text-secondary-foreground">
                <UserX className="mt-0.5 size-3.5 shrink-0" />
                <p>
                  以下客户经理不在组织表中（客户经理按姓名解析），相关行已失败：
                  <span className="font-medium">{result.unmatched_managers.join("、")}</span>。
                  请先到{" "}
                  <Link to="/settings" className="font-medium underline underline-offset-2">
                    系统设置 → 组织维护
                  </Link>{" "}
                  补录人员，再重新导入这些行。
                </p>
              </div>
            ) : null}

            {result.errors.length > 0 ? (
              <div className="flex flex-col gap-1.5 rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2">
                <p className="text-[12.5px] font-medium text-destructive">
                  {result.failed} 行导入失败（其余行已正常入库，未整批回滚）：
                </p>
                <ul className="flex max-h-52 flex-col gap-1 overflow-y-auto pr-1 text-[12.5px] leading-snug text-destructive/90">
                  {result.errors.map((item, index) => (
                    <li key={`${item.row}-${index}`}>
                      第 {item.row} 行：{item.reason}
                      {item.code ? (
                        <span className="text-destructive/70">（直营码 {item.code}）</span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            {result.created > 0 ? (
              <p className="text-[12.5px] leading-snug text-muted-foreground">
                新建的 {result.created} 位客户若 CSV 未填「板块」，会先落在「未归类」视图，
                可在那里统一归类。
              </p>
            ) : null}
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <Input
              type="file"
              accept=".csv,text/csv"
              aria-label="选择客户 CSV 文件"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
            <p className="text-[12.5px] leading-relaxed text-muted-foreground">
              UTF-8 编码（模板自带 BOM，Excel 直开不乱码）。业务键是
              <span className="text-foreground/85">「直营码」</span>：相同直营码即更新该客户的非空字段，
              未提及的客户不受影响 —— 所以<span className="text-foreground/85">无需导出全量</span>，
              只写要新增或修改的行即可。不确定格式时可先「下载模板」。
            </p>
            <CustomerCsvFieldGuide onDownloadTemplate={onDownloadTemplate} />
            {error ? (
              <p role="alert" className="text-[12.5px] leading-snug text-destructive">
                {error}
              </p>
            ) : null}
          </div>
        )}

        <DialogFooter>
          {result ? (
            <Button size="sm" onClick={close}>
              完成
            </Button>
          ) : (
            <>
              <Button variant="outline" size="sm" disabled={importMutation.isPending} onClick={close}>
                取消
              </Button>
              <Button
                size="sm"
                disabled={!file || importMutation.isPending}
                onClick={() => file && importMutation.mutate(file)}
              >
                {importMutation.isPending ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <FileUp className="size-3.5" />
                )}
                开始导入
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * CSV 字段说明（可折叠）。
 *
 * **这是「每列怎么填」的唯一去处** —— 模板刻意保持纯 CSV（要能被 Excel 直接打开、
 * 被脚本直接读），说明文字塞进去会破坏它；后端的模板接口也不返回字段说明。
 * 列名与分隔符从 `@/api/customers` 的常量拼出，与后端口径同源。
 */
function CustomerCsvFieldGuide({ onDownloadTemplate }: { onDownloadTemplate: () => void }) {
  return (
    <details className="rounded-md border border-border bg-muted/25 px-3 py-2">
      <summary className="cursor-pointer select-none text-[12.5px] font-medium text-foreground/85">
        字段说明（每列怎么填）
      </summary>
      <div className="mt-2 flex flex-col gap-2 text-[12.5px] leading-relaxed text-muted-foreground">
        <p>
          表头必须包含这些 {CUSTOMER_CSV_COLUMNS.length} 列（顺序可不同，缺「直营码」「客户名」会整批拒绝）：
          <span className="text-foreground/85">{CUSTOMER_CSV_COLUMNS.join("、")}</span>。
        </p>
        <ul className="flex list-disc flex-col gap-1 pl-4">
          <li>
            <span className="text-foreground/85">直营码</span>：必填，客户唯一业务键 ——
            相同直营码视为同一个客户（只更新非空字段），不会重复建行。
          </li>
          <li>
            <span className="text-foreground/85">客户名</span>：必填。
          </li>
          <li>
            <span className="text-foreground/85">板块</span>：多值列，单元格内用
            <span className="text-foreground/85"> {CUSTOMER_CSV_MULTI_SEPARATOR} </span>
            分隔（顿号、逗号亦可），如「板块甲{CUSTOMER_CSV_MULTI_SEPARATOR}板块乙」。
            这一列填了就以它为准（整体替换该客户的板块归属），
            <span className="text-foreground/85">留空表示不改动</span>；
            板块名须在「板块管理」中已存在且启用，否则该行失败。
          </li>
          <li>
            <span className="text-foreground/85">客户经理</span>：填组织表成员的
            <span className="text-foreground/85">姓名</span>（不填工号）；
            须在「系统设置 → 组织维护」中已存在，否则该行失败；留空表示不改动。
          </li>
          <li>
            <span className="text-foreground/85">重点客户</span>：填 是/否（或 true/false、1/0）；
            <span className="text-foreground/85"> 只增不减 </span>——
            写「否」不会取消已有的重点标记或上游 CRM 标记。
          </li>
          <li>
            <span className="text-foreground/85">区县 / 服务中心 / 联系人 / 电话 / 地址 / 备注</span>：普通文本。
          </li>
          <li>留空的单元格 = 未提供，更新时不会把已有值清掉。</li>
        </ul>
        <div>
          <Button size="sm" variant="outline" onClick={onDownloadTemplate}>
            <FileDown className="size-3.5" /> 下载模板
          </Button>
        </div>
      </div>
    </details>
  );
}

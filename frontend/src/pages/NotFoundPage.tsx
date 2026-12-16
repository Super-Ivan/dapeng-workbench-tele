import { Link } from "react-router-dom";

import { Button } from "@/components/ui/button";

export function NotFoundPage() {
  return (
    <div className="flex min-h-[55vh] flex-col items-center justify-center gap-3 text-center">
      <p className="text-2xl font-semibold text-muted-foreground">404</p>
      <p className="text-[13px] text-muted-foreground">页面不存在，可能已被移动或尚未实现。</p>
      <Button variant="outline" size="sm" asChild>
        <Link to="/">返回首页</Link>
      </Button>
    </div>
  );
}

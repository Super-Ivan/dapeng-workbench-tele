"""统一口令哈希生成器（CLI）。

用法：
    python -m app.scripts.hash_password "你的口令"
    python -m app.scripts.hash_password            # 交互式输入（不回显）

输出的哈希写入 `.env` 的 `AUTH_PASSWORD_HASH=`。
**不要**把明文口令写进任何文件或提交进版本库。

哈希与校验的实现统一放在 `app.security`，本脚本只负责命令行交互 ——
避免"脚本一套、服务一套"两处实现漂移。
"""

from __future__ import annotations

import getpass
import sys

from app.security import hash_password


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv

    if args and args[0] in {"-h", "--help"}:
        print(__doc__)
        return 0

    if args:
        plain = args[0]
    else:
        plain = getpass.getpass("请输入统一口令：")
        confirm = getpass.getpass("再次输入确认：")
        if plain != confirm:
            print("两次输入不一致。", file=sys.stderr)
            return 1

    try:
        hashed = hash_password(plain)
    except ValueError as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1

    print()
    print("将下面这一行写入 .env（或直接复制到部署环境的对应变量）：")
    print()
    print(f"AUTH_PASSWORD_HASH={hashed}")
    print()
    print("提示：改这个值并重启服务，已签发的会话会全部失效（会话密钥由其派生）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

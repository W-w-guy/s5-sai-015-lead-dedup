# -*- coding: utf-8 -*-
"""打包 + 校验和。

四条跨平台坑在这里一次性掐死（都是踩过的）：
  1) 文本 CRLF —— 上游一律 newline="\n" 写；本脚本读字节不改，只在打包前断言无 CR；
  2) SHA256SUMS 不列自身（列了 sha256sum -c 恒 1 条 FAIL）；
  3) report/ 与 dist/ 是运行产物快照，不进包也不进校验和；
  4) zip 条目固定 date_time / create_system / STORED，使两侧字节可比、连打两次 sha 相同。
另外：排除规则用「下划线开头一律排除 + 白名单例外」，
      列举式前缀表必然漏（#2055/#2153/#2553 各踩过一次）。
"""
import hashlib
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", "report", "reports", "dist",
             "_pgdata", "prop"}  # prop/ 是投标期私有件（含报价与策略），绝不进包
# 下划线开头的临时件一律排除，但这些必须留
KEEP_NAMES = {"__init__.py", "__main__.py"}
SKIP_FILES = {"SHA256SUMS.txt", ".gitattributes", ".gitignore"}  # git 专用，不进交付包
SUMS_SKIP_DIRS = {"report", "reports"}
FIXED_DT = (2026, 1, 1, 0, 0, 0)
# .jsonl 必须在内：data/*.jsonl 是交付数据，买家 clone 后同样受 CRLF 影响
TEXT_EXT = {".py", ".md", ".csv", ".txt", ".json", ".jsonl", ".yml", ".yaml",
            ".ini", ".sql", ".html", ".cfg", ".toml", ".sh"}


def sha(path):
    h = hashlib.sha256()
    h.update(open(path, "rb").read())
    return h.hexdigest()


def walk(root):
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith("_"))
        for fn in sorted(fns):
            if fn in SKIP_FILES or fn.endswith(".pyc"):
                continue
            if fn.startswith("_") and fn not in KEEP_NAMES:
                continue
            fp = os.path.join(dp, fn)
            yield fp, os.path.relpath(fp, root).replace(os.sep, "/")


def write_sums(root, items):
    lines = ["%s  %s" % (sha(fp), rel) for fp, rel in items]
    path = os.path.join(root, "SHA256SUMS.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
        f.write("# 本文件不列出自身；report/ 与 dist/ 为运行产物快照，不参与校验。\n")
    return path, len(lines)


def build(root, zip_path):
    items = list(walk(root))
    non_ascii = [rel for _, rel in items if not rel.isascii()]
    if non_ascii:
        print("NON-ASCII FILENAME", non_ascii)
        return 2
    # 打包前查 CR：文本文件必须纯 LF，否则 Linux clone 后 sha256sum -c 会 FAILED
    bad_cr = []
    for fp, rel in items:
        # 查任意 CR（不只是 \r\n）：孤立 \r 同样让 Linux 侧内容不一致，
        # 且常由「文档里写 \r 说明」手误产生（本次 CROSS_PLATFORM.md 就踩到）
        if os.path.splitext(fp)[1].lower() in TEXT_EXT and b"\r" in open(fp, "rb").read():
            bad_cr.append(rel)
    if bad_cr:
        print("含 CR 的文本文件（先转 LF）：", bad_cr)
        return 3
    sums_items = [it for it in items
                  if not any(it[1].startswith(d + "/") for d in SUMS_SKIP_DIRS)]
    sums, n = write_sums(root, sums_items)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as z:
        for fp, rel in items + [(sums, "SHA256SUMS.txt")]:
            zi = zipfile.ZipInfo(rel, date_time=FIXED_DT)
            zi.create_system = 0
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o600 << 16
            z.writestr(zi, open(fp, "rb").read())
    inits = [rel for _, rel in items if rel.endswith(("__init__.py", "__main__.py"))]
    print("FILES %d  SHA256SUMS %d  ZIP %d bytes  sha256 %s"
          % (len(items) + 1, n, os.path.getsize(zip_path), sha(zip_path)))
    print("__init__/__main__ 在包内：%s" % inits)
    return 0


def verify_sums(root):
    path = os.path.join(root, "SHA256SUMS.txt")
    n, bad = 0, []
    for ln in open(path, encoding="utf-8"):
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        n += 1
        h, _, rel = ln.partition("  ")
        fp = os.path.join(root, rel)
        if not os.path.exists(fp) or sha(fp) != h:
            bad.append(rel)
    return n, bad


if __name__ == "__main__":
    sys.exit(build(ROOT, sys.argv[1] if len(sys.argv) > 1
                   else os.path.join(os.path.dirname(ROOT),
                                     os.path.basename(ROOT) + ".zip")))

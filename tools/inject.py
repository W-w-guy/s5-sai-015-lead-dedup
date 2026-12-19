# -*- coding: utf-8 -*-
"""缺陷注入自测：证明 verify / make_zip 里的断言不是摆设。

每条注入都做三件事：
  1) 断言「注入真的改动了文件」（锚点没命中要报 INVALID，不能安静通过）；
  2) 跑对应校验，必须失败（rc != 0 且输出里出现该条规则的关键词）；
  3) 全程在临时副本里做，交付树只读——跑完比对交付树 sha256 前后一致。

    python tools/inject.py            # 跑全部注入
    python tools/inject.py --list     # 只列清单

★ 为什么 CR 那两条必须用字节级注入：Python 的 universal newlines 会把 \r\n
  归一成 \n，用文本模式读进来再写回去就变 LF，断言永远看不到 CR——那样
  「跨平台一致性」等于没验（#2335 实测踩过）。所以这里用 open(...,"wb") 直写字节。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def sha_tree(root):
    """交付树快照（只算会被打包的文件），用于证明注入没污染源树。"""
    out = {}
    skip_dirs = {"__pycache__", ".git", ".pytest_cache", "reports", "report",
                 "dist", "prop", "_pgdata", ".hypothesis"}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in skip_dirs and not d.startswith("_")]
        for f in fns:
            if f.endswith((".pyc", ".zip")):
                continue
            # 下划线开头的是本地临时件（日志/探针），不是交付件；
            # 但 __init__.py / __main__.py 是交付件，必须留在快照里。
            if f.startswith("_") and f not in ("__init__.py", "__main__.py"):
                continue
            fp = os.path.join(dp, f)
            out[os.path.relpath(fp, root).replace(os.sep, "/")] = \
                hashlib.sha256(open(fp, "rb").read()).hexdigest()
    return out


def copy_tree(src, dst):
    skip_dirs = {"__pycache__", ".git", ".pytest_cache", "prop", "_pgdata"}
    os.makedirs(dst, exist_ok=True)
    for dp, dns, fns in os.walk(src):
        dns[:] = [d for d in dns if d not in skip_dirs]
        rel = os.path.relpath(dp, src)
        tgt = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(tgt, exist_ok=True)
        for f in fns:
            if f.endswith((".pyc", ".zip")):
                continue
            try:
                shutil.copy2(os.path.join(dp, f), os.path.join(tgt, f))
            except OSError:
                pass


def patch_text(root, rel, old, new):
    """文本替换。返回 True=改动了；False=锚点没命中（调用方须报 INVALID）。"""
    fp = os.path.join(root, rel)
    src = open(fp, encoding="utf-8").read()
    if old not in src:
        return False
    open(fp, "w", encoding="utf-8", newline="\n").write(src.replace(old, new, 1))
    return True


def patch_bytes(root, rel, suffix=b"\r\n"):
    """字节级注入：在文件末尾追加一个孤立 CR（文本模式永远表达不出来）。"""
    fp = os.path.join(root, rel)
    with open(fp, "ab") as fh:
        fh.write(suffix)
    return True


def run(args, cwd):
    r = subprocess.run([PY] + args, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


# (编号, 说明, 注入函数(fn(root)->bool), 校验命令, 失败输出里应出现的关键词)
INJECTIONS = [
    ("I01", "README.md 尾部注入孤立 CR（字节级）", lambda r: patch_bytes(r, "README.md"),
     ["tools/make_zip.py", "_inj.zip"], "含 CR"),

    ("I02", "data/leads_10000.jsonl 尾部注入 CRLF（字节级，数据文件）",
     lambda r: patch_bytes(r, "data/leads_10000.jsonl", b"\r\n"),
     ["tools/make_zip.py", "_inj.zip"], "含 CR"),

    ("I03", "把 credit_code 改回 18 位纯数字（PNG 正则应命中）",
     lambda r: patch_text(r, "data/leads_10000.jsonl",
                          '"credit_code": "91999999MA', '"credit_code": "9199999900'),
     ["verify.py", "--no-pg"], "hits"),

    ("I04", "归一函数去掉后缀剥离（同名变体不再归一相同）",
     lambda r: patch_text(r, "dedup/normalize.py", 'SUFFIXES = (', 'SUFFIXES_DISABLED = ('),
     ["verify.py", "--no-pg"], "AC1"),

    ("I05", "精确命中不再标记 exact（AC2 召回失败）",
     lambda r: patch_text(r, "dedup/recall.py",
                          'c["exact"] = bool(c.get("exact"))', 'c["exact"] = False'),
     ["verify.py", "--no-pg"], "AC2"),

    # ---- 2026-12-19 返工新增：PG 下推相关的反向注入（证明这些断言不是摆设） ----
    ("I08", "PgStore 失去 recall 方法（召回又被旁路回内存版）",
     lambda r: patch_text(r, "dedup/store.py",
                          "    def recall(self, me):\n        c = self.conn",
                          "    def recall_disabled(self, me):\n        c = self.conn"),
     ["verify.py", "--no-pg"], "PgStore 提供 get_lead / recall / explain"),

    ("I09", "模糊段退回 similarity(...) >= 0.6（函数调用，走不了 GIN 索引）",
     lambda r: patch_text(r, "dedup/store.py",
                          "  AND s.norm_name % :q\nORDER BY sim DESC, s.id\nLIMIT :topn",
                          "  AND similarity(s.norm_name, :q) >= 0.6\nORDER BY sim DESC, s.id\nLIMIT :topn"),
     ["verify.py", "--no-pg"], "模糊段 SQL 用 pg_trgm"),

    ("I10", "召回 SQL 只覆盖线索一类（丢掉会员企业与已签约客户）",
     lambda r: patch_text(r, "dedup/store.py",
                          "_WHERE_SCOPE = \"\"\"\n  AND s.candidate_type IN ('lead', 'member', 'customer')\"\"\"",
                          "_WHERE_SCOPE = \"\"\"\n  AND s.candidate_type IN ('lead')\"\"\""),
     ["verify.py", "--no-pg"], "召回 SQL 覆盖三类主体"),

    ("I06", "AC2 金标改成写死全 True（反向对照失去判别力）",
     lambda r: patch_text(r, "verify.py",
                          'gold = {"L1": "L2", "L2": "L1"}',
                          'gold = {"L1": "L2", "L2": "L1", "L3": "L1"}'),
     ["verify.py", "--no-pg"], "exact_precision"),

    ("I07", "邮箱正则退化成永不匹配（检查器失明）",
     lambda r: patch_text(r, "verify.py",
                          r'r"[A-Za-z]{2,24}(?![A-Za-z0-9.-])"',
                          r'r"[A-Z]{999}(?![A-Za-z0-9.-])"'),
     ["verify.py", "--no-pg"], "反证"),
]


def main(argv):
    if "--list" in argv:
        for n, desc, _fn, _cmd, _kw in INJECTIONS:
            print("%s  %s" % (n, desc))
        return 0

    before = sha_tree(HERE)
    caught = missed = invalid = 0
    for num, desc, fn, cmd, keyword in INJECTIONS:
        tmp = tempfile.mkdtemp(prefix="inj_%s_" % num)
        work = os.path.join(tmp, "pkg")
        copy_tree(HERE, work)
        ok = fn(work)
        if not ok:
            print("[INVALID] %s 锚点没命中，注入没生效 —— 这条不算抓到" % num)
            invalid += 1
            continue
        rc, out = run(cmd, work)
        hit = rc != 0 and (keyword in out)
        if hit:
            print("[CAUGHT ] %s %s  -> 校验正确地变红了（rc=%d，含关键词 %r）"
                  % (num, desc, rc, keyword))
            caught += 1
        else:
            print("[MISSED ] %s %s  -> 注入后校验仍然通过（rc=%d）" % (num, desc, rc))
            missed += 1

    after = sha_tree(HERE)
    if before != after:
        diff = sorted(set(before) ^ set(after)) + \
               sorted(k for k in before if k in after and before[k] != after[k])
        print("\n[FAIL] 交付树被改动：%s" % diff[:5])
        return 2

    total = len(INJECTIONS)
    print("\nINJECT SUMMARY  抓到 %d/%d，未抓 %d，失效 %d" % (caught, total, missed, invalid))
    print("（每行 CAUGHT 都是「故意改坏后校验变红」，这是它应该有的样子；要看的是 MISSED）")
    return 0 if (missed == 0 and invalid == 0) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

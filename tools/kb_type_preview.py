#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排版样张：用引擎里的 `_ANS_TYPE` 令牌渲染一页参考卡，改字体/字号前后先看这里。

为什么单独有这个脚本：字体风格散落在 CSS 里时，改一次要开 HTML 页面、翻源码、再截屏；
把令牌抽出来后，**改风格只改 `kb_engine.py` 的 `_ANS_TYPE`**，然后跑这条命令出样张：

    python tools/kb_type_preview.py                     # 写到 %TEMP%/kb-type-preview.html
    python tools/kb_type_preview.py --out t.html        # 指定输出
    python tools/kb_type_preview.py --open              # 生成后直接打开

样张里的内容与真实「参考文献」条目同构：题目行 / 期刊·年份·作者 / 原文段落，方便对比字号层级。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "kb_engine.py"

SAMPLE_TITLE = "Nucleation and coalescence of graphene domains on copper"
SAMPLE_QUOTE = (
    "This allowed us to use an initial growth temperature of 900 °C, i.e. well below the copper "
    "melting point, Tm. As a consequence, the growth of graphene domains with a single orientation "
    "is expected to be favoured."
)


def load_engine():
    spec = importlib.util.spec_from_file_location("kb_engine_type_preview", ENGINE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_html(eng) -> str:
    t = eng._ANS_TYPE
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>kb-rag 排版样张</title>
<style>
  body{{margin:0;padding:28px;background:#eef0f4;color:#1d2430;
       font:14px/1.6 {t["sans"]}}}
  .page{{max-width:880px;margin:0 auto}}
  h1{{font-size:19px;margin:0 0 4px}}
  .sub{{color:#8b94a3;font-size:12.5px;margin-bottom:18px}}
  .card{{background:#fff;border:1px solid #e3e6eb;border-radius:10px;padding:18px 20px}}
  .ev-t{{font-size:var(--kb-title-size,{t["title_size"]});font-weight:{t["title_weight"]};
        margin-bottom:2px}}
  .refn{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;color:#4a9eff;
        margin-right:7px;font-size:var(--kb-refn-size,{t["refn_size"]});font-weight:{t["refn_weight"]}}}
  .ev-m{{font-size:var(--kb-meta-size,{t["meta_size"]});color:#5b6472;margin-bottom:8px}}
  .ev-q{{margin:8px 0 0;padding:9px 14px;border-left:3px solid #e3e6eb;background:#f7f9fc;
        border-radius:0 6px 6px 0;
        font-family:var(--kb-serif,{t["serif"]});
        font-size:var(--kb-quote-size,{t["quote_size"]});
        line-height:var(--kb-quote-lh,{t["quote_lh"]});
        text-align:{t["quote_align"]}}}
  .ev-q .hl{{background:var(--mark,#fff2c2);color:var(--mark-ink,#5a4300);padding:0 2px;border-radius:3px}}
  .note{{color:#8b94a3;font-size:var(--kb-note-size,{t["note_size"]});margin-top:18px}}
  details{{margin-top:12px;font-size:12px;color:#8b94a3}}
  code{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}}
</style></head>
<body><div class="page">
  <h1>kb-rag 排版样张</h1>
  <div class="sub">令牌来自 <code>kb_engine.py › _ANS_TYPE</code>；改字体/字号只改那张表，然后重跑本脚本。</div>
  <div class="card">
    <div class="ev-t"><span class="refn">[1]</span>{SAMPLE_TITLE}</div>
    <div class="ev-m"><i>Carbon</i> · <b>2024</b> · Author A; Author B · DOI 10.5555/12345678</div>
    <div class="ev-q">{SAMPLE_QUOTE.replace("900 °C", '<span class="hl">900 °C</span>')}</div>
    <div class="note">以上内容全部由 kb-rag 查询本地 318 篇文献整理：检索 1 次 · 扫描 23,680 块 ·
      精排 1 轮；主题相关 12 篇（高度相关 3 篇），耗时 1.2 s。</div>
  </div>
  <details><summary>当前令牌</summary><pre>{
      chr(10).join(f"{k}: {v}" for k, v in t.items())}</pre></details>
</div></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="kb-rag 排版样张")
    ap.add_argument("--out", default=None, help="输出 HTML 路径（默认 %TEMP%/kb-type-preview.html）")
    ap.add_argument("--open", action="store_true", help="生成后用系统默认浏览器打开")
    args = ap.parse_args()

    eng = load_engine()
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / "kb-type-preview.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_html(eng), encoding="utf-8")
    print("排版样张：", out)
    if args.open:
        try:
            os.startfile(str(out))          # Windows
        except AttributeError:
            import subprocess
            subprocess.run(["xdg-open", str(out)], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())

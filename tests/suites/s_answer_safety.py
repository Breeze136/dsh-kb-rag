"""答案页安全与鲁棒（离线）：注入、数值域、块类型归一、校验器、CSS 层。

每条都对应 2026-11-29 外部审计里一个**实测可复现**的缺陷（批 2）。这些不是"风格问题"：
`</style>` 大小写绕过能执行脚本、`_ans_sup` 未转义能注入 HTML、区间值被折成中点会把
"一段范围"伪装成"一个实测点"、`values:[4.5,8.7]` 会让整份答案页消失。

只走渲染纯函数（不拉引擎、不写盘），毫秒级。
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import load_engine                                       # noqa: E402

SUITE = {"id": "answer_safety", "title": "答案页安全：注入 / 数值 / 类型归一 / 校验", "tags": ["fast"]}


class _ScriptCounter(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = 0

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts += 1


def _count_scripts(page):
    c = _ScriptCounter()
    c.feed(page)
    return c.scripts


def run(ctx):
    k = load_engine("kbe_safety")

    # ① theme.css 的 `</style` 必须大小写不敏感地转义（否则注入 <script>）
    injected = k._ans_render({
        "template": "instant", "fields": {"answer": "A"},
        "theme": {"css": "</StYlE><script>alert(9)</script><style>"},
    })
    baseline = k._ans_render({"template": "instant", "fields": {"answer": "A"}})
    ctx.check("theme.css 的 </StYlE> 不能变成真的 script 元素",
              _count_scripts(injected) == _count_scripts(baseline),
              "%d vs %d" % (_count_scripts(injected), _count_scripts(baseline)))
    ctx.check("selfcheck 对可疑内联脚本报警（不再返回空）",
              any("内联脚本" in e for e in k._ans_selfcheck(injected)), k._ans_selfcheck(injected))

    # ② refs 里的 HTML 必须被转义（旧实现整块直通）
    sup_page = k._ans_render({"template": "review", "evidence": [{"title": "T"}],
                              "fields": {"limits": [{"text": "x", "refs": ["<img src=x onerror=alert(7)>"]}]}})
    ctx.check("refs 里的 HTML 被转义，不进入页面", "<img src=x onerror=alert(7)>" not in sup_page)

    # ③ layout/template 直拼 <body class> 不能注入事件属性
    body_page = k._ans_render({"template": 'x" onload="alert(1)',
                               "layout": 'card" onmouseover="alert(2)',
                               "fields": {"answer": "A"}})
    body_tag = (re.search(r"<body[^>]*>", body_page) or [""])[0]
    ctx.check("body class 只保留白名单字符（无 on* 属性）",
              not re.search(r"\son[a-z]+\s*=", body_tag, re.I), body_tag[:100])

    # ④ 非有限数不得抛异常（JSON 的 1e400 会给 inf）
    for value, label in ((float("inf"), "inf"), (float("nan"), "nan"), (5e-324, "次正规数")):
        try:
            got = k._ans_fmt_num(value)
            ok = isinstance(got, str) and got != ""
        except Exception as exc:                                       # noqa: BLE001
            ok, got = False, "%s: %s" % (type(exc).__name__, exc)
        ctx.check("_ans_fmt_num(%s) 返回字符串而不抛" % label, ok, got)

    # ⑤ TeX 乘号不能被解析成首个数（$2.5\times10^{4}$ → 25000，不是 2.5）
    rec = k._ans_num_parse(r"$2.5\times10^{4}$")
    ctx.check("TeX 乘号解析正确（2.5×10⁴ = 25000）", abs((rec.get("v") or 0) - 25000) < 1,
              rec.get("v"))

    # ⑥ 区间值：条从下界画到上界，显示端点而不是中点
    bars = k._ans_render({"template": "numeric", "fields": {"numbers": {"unit": "°C", "items": [
        {"label": "rng", "value": "852–934 °C"}, {"label": "pt", "value": "620"}]}}})
    widths = re.findall(r'<span class="vbar[^"]*" style="left:([\d.]+)%;width:([\d.]+)%', bars)
    ctx.check("区间条按区间画（宽 > 0 且起点不是中点）",
              bool(widths) and float(widths[0][1]) > 0 and float(widths[0][0]) > 50, widths[:2])
    ctx.check("区间显示端点而非中点", "852–934" in bars and "893" not in bars)

    # ⑦ 负值不能是空条（旧判据对负数恒真，宽度恒 0）
    neg = k._ans_render({"template": "numeric", "fields": {"numbers": {"items": [
        {"label": "up", "value": "10"}, {"label": "down", "value": "-5"}]}}})
    neg_widths = re.findall(r'<span class="vbar[^"]*" style="left:[\d.]+%;width:([\d.]+)%', neg)
    ctx.check("负值条的宽度 > 0", bool(neg_widths) and all(float(w) > 0 for w in neg_widths), neg_widths)

    # ⑧ 单序列图（values / series 裸数字）不得抛 TypeError
    for env, label in (({"template": "numeric", "fields": {"trend": {"values": [4.5, 8.7]}}}, "values"),
                       ({"template": "numeric", "fields": {"trend": {"series": [10, 20, 30]}}}, "series")):
        try:
            page = k._ans_render(env)
            ok = bool(page)
        except Exception as exc:                                       # noqa: BLE001
            ok, page = False, "%s: %s" % (type(exc).__name__, exc)
        ctx.check("图表单序列写法（%s）不崩" % label, ok)

    # ⑨ dispute / qa / deriv 传单个 dict 不得 AttributeError
    for env, label in (({"template": "dispute", "fields": {"issues": {"issue": "x"}}}, "dispute"),
                       ({"template": "qa", "fields": {"questions": {"q": "问", "a": ["答"]}}}, "qa"),
                       ({"template": "derivation", "fields": {"deriv": {"h": "步", "p": "说"}}}, "deriv")):
        try:
            k._ans_render(env)
            ok = True
        except Exception as exc:                                       # noqa: BLE001
            ok = "%s: %s" % (type(exc).__name__, exc)
        ctx.check("%s 传单个 dict 不崩" % label, ok is True, ok)

    # ⑩ 校验器自身不能被脏 refs 打挂；summary_refs 也要校验
    try:
        got = k._ans_validate({"evidence": [{}], "fields": {"x": {"refs": ["1", 0]}}})
        ok = isinstance(got, list) and bool(got)
    except Exception as exc:                                           # noqa: BLE001
        ok, got = False, "%s: %s" % (type(exc).__name__, exc)
    ctx.check("混合类型 refs 不再 TypeError，且报出越界", ok, got)
    ctx.check("summary_refs 越界被校验出",
              bool(k._ans_validate({"evidence": [{}], "summary_refs": [99, 42]})))

    # ⑪ 漏拼的 CSS 层：格内条 / skip link / layout-doc
    page = k._ans_render({"template": "compare", "layout": "doc",
                          "fields": {"matrix": "| a |\n|---|\n| 1 |"}})
    css = (re.search(r"<style[^>]*>(.*?)</style>", page, re.S) or [None, ""])[1]
    for sel in (".cellbar", ".skip", "body.layout-doc"):
        ctx.check("CSS 里存在 %s 规则" % sel, sel in css)

    # ⑫ 公式页的 selfcheck 不得假报“外部依赖”
    math_page = k._ans_render({"template": "derivation",
                               "fields": {"deriv": [{"h": "第一步", "tex": "E=mc^2"}]}})
    errs = k._ans_selfcheck(math_page)
    ctx.check("公式页 selfcheck 不再假报外部依赖", not any("外部依赖" in e for e in errs), errs)

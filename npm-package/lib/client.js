// kb-rag — 客户端半边（浏览器侧；npm 包形态）
//
// 为什么是这个格式：DSH 的客户端插件包不是普通 ESM，而是 **lazy-CJS bundle** ——
// 脚本执行时只在页面全局 `window.__ModuleLoader__` 上注册一个工厂，真正的副作用
// （注册插槽、注入 CSS）都在 factory 里、在被 materialize 时才跑。
// 依据：@deepseek-ai/dsh-client-modules 的类型说明与随包分发的客户端 bundle 形态
//      （`ClientPluginHandoff { id, factory }`，id 必须等于包名）。
//
// ⚠️ 待验证：官方没有给出第三方包手写该 bundle 的公开规范（是否接受手写、
//    require("react") 的外部化规则等）。本文件按随包 bundle 的等价形态书写，
//    需在真实 Web GUI 里确认能加载；加载失败**不影响**核心功能（工具与 markdown 来源链接
//    由宿主侧渲染，客户端半边只是把它渲染成卡片）。
//
// 提供三件事：
//   ① kb_search / kb_rag 的**来源卡片**（tool.call.toolview 插槽）：
//      优先用宿主给的 presentationMeta（结构化 sources），没有就退回解析结果文本里的 markdown 链接。
//   ② 等待态与入库卡片（同样是 tool.call.toolview 插槽）：
//      kb_search / kb_rag 在调用期间显示阶段 + 已等待秒数；kb_ingest / kb_zotero 有独立卡片，
//      调用中显示路径与开关，返回后显示 job_id / 待处理篇数 / totals —— 这两个是真正要等几分钟的调用。
//   ③ 会话标题栏的 **kb 指示条**（conversation.session.header.actions 插槽）：
//      显示 kb-rag 已启用，并把 /kb 可用命令写进 title（客户端读取宿主状态需要额外通道，暂不臆造）。

window.__ModuleLoader__.load({
  id: "dsh-kb-rag",
  factory: (require) => {
    var module = { exports: {} };
    var exports = module.exports;

    const React = require("react");
    const inject = ["slots"];

    // 客户端只做展示，术语与宿主保持一套：宿主 renderSources 里的 MODE_LABEL 与此一一对应。
    // 工具总数（与宿主 npm-package/lib/index.js 的 TOTAL_TOOLS 同步；客户端 bundle 无法 import 宿主常量）
    const TOTAL_TOOLS = 15;
    const DEPTH_LABEL = { quick: "快速检索", deep: "深度检索" };
    const MODE_LABEL = { hybrid: "混合检索", keyword: "关键词检索", vector: "向量检索" };
    const TEMPLATE_LABEL = {
      instant: "直答卡", review: "综述", method: "方法", compare: "对比表", numeric: "数值",
      timeline: "时间线", concept: "概念", dispute: "争议", derivation: "推导", qa: "问答",
    };

    // tool-call 的 arguments 可能是 JSON 字符串（流式拼装时也可能是半截），也可能是已解析对象。
    function parseArgs(block) {
      const raw = block ? block.arguments : undefined;
      if (raw === null || raw === undefined) return {};
      if (typeof raw === "object") return raw;
      try { return JSON.parse(String(raw || "{}")); } catch (e) { return {}; }
    }

    // ── 宿主契约（DSH 0.2.x）──────────────────────────────────────────────────
    // toolview 拿到的是 { phase: 'preparing' | 'start' | 'result', block, ... }：
    //   start   → block 是 StartedToolCall：{ phase:'start', argsRaw: '{"query":…}' }
    //   result  → block 是 ToolResultNode：{ kind:'tool-result', call:{argsRaw}, meta }
    // 旧实现按 block.type === 'tool-call' 判断，0.2 下 type 恒为 undefined ——
    // 结果四张卡片永远空白，而且 keyed slot 命中会**替换**掉通用工具行。
    function phaseOf(props) {
      const p = props ? props.phase : undefined;
      if (p === "result" || p === "preparing" || p === "start") return p;
      const b = props ? props.block : undefined;   // 兼容 0.1.x 宿主
      if (b && (b.kind === "tool-result" || b.type === "tool-result")) return "result";
      if (b && b.type === "tool-call") return "start";
      return b ? "start" : "unknown";
    }

    function argsOf(props) {
      const b = props ? props.block : undefined;
      if (b === null || b === undefined) return {};
      let raw = b.argsRaw;                                   // start 阶段
      if (raw === undefined && b.call && typeof b.call === "object") {
        raw = b.call.argsRaw;                                // result 阶段
      }
      if (raw === undefined) return parseArgs(b);            // 老宿主：block.arguments
      if (raw === null) return {};
      if (typeof raw === "object") return raw;
      try { return JSON.parse(String(raw || "{}")); } catch (e) { return {}; }
    }

    function baseName(p) {
      const parts = String(p || "").split(/[\\/]/).filter(Boolean);
      return parts.length > 0 ? parts[parts.length - 1] : String(p || "");
    }

    function fmtMs(ms) {
      if (typeof ms !== "number" || !isFinite(ms) || ms < 0) return "";
      return ms < 1000 ? Math.round(ms) + "ms" : (ms / 1000).toFixed(1) + "s";
    }

    // 等待秒表：只在 tool-call 阶段走，卡片换成结果后 effect 清理、读数归零。
    // 纯前端计时 —— 静态 npm 半边没有 host.call 通道，这是不依赖宿主的唯一进度信号。
    function useElapsed(active) {
      const [sec, setSec] = React.useState(0);
      React.useEffect(function () {
        if (active !== true) { setSec(0); return undefined; }
        const t0 = Date.now();
        const id = setInterval(function () {
          setSec(Math.floor((Date.now() - t0) / 1000));
        }, 1000);
        return function () { clearInterval(id); };
      }, [active]);
      return active === true ? sec : 0;
    }

    function apply(ctx) {
      const slots = ctx.get("slots");
      if (slots === undefined) return;

      // ── 聊天里的引用块样式（标题栏「字」按钮可开关）──────────────────────────
      // 宿主的 markdown 渲染器不接受内联 HTML（bundle 里没有 rehype-raw / allowDangerousHtml），
      // 所以"让聊天里的原文段落像论文引用"只能靠 CSS：一条窄规则，只碰 markdown 引用块。
      // 开关写在 localStorage（刷新后保持），默认开；字体与 kb_engine.py 的 _ANS_TYPE.serif 同栈。
      const FONT_PREF_KEY = "kb-rag.chatFont";
      // 本插件注入到 document.head 的样式元素。卸载 / HMR 时由 ctx.effect 的清理函数一起拆掉，
      // 否则实时替换插件后旧规则仍留在页面上。
      const ownedStyleEls = new Set();
      function dropOwnedStyles() {
        ownedStyleEls.forEach(function (el) {
          try { if (el && el.parentNode) el.parentNode.removeChild(el); } catch (e) { /* 已不在 DOM */ }
        });
        ownedStyleEls.clear();
        barCssReady = false;
      }
      const CHAT_TYPE = {
        quote: '"Times New Roman","Nimbus Roman",Georgia,"Songti SC","SimSun",serif',
        quoteLh: "1.78",
        // 引用块的「强调色卡片」（用户 2026-12-07 从五版里选了 D 版）：左侧强调色条 + 浅色底 + 编号徽章。
        // 像代码块那样一眼划出边界，但保留论文排版、链接、上下标 —— 所以**不是**代码围栏。
        // 颜色使用宿主 0.3+ 的主题 token（--dsw-alias-*），并用 color-mix 做半透明洗色；
        // 紧跟一条硬编码 rgba 作为老主题/不支持 color-mix 时的兜底。
        // 盒子属性带 !important：宿主的 .markdown blockquote 自带 padding / border-left，
        // 选择器权重与本规则同级，只靠"后注入"才赢；盒子属性被宿主的类规则抢回去的概率更高。
        card: "background:rgba(74,140,247,.055)!important;"
          + "background:color-mix(in srgb,var(--dsw-alias-brand-primary,#4a8cf7) 6%,transparent)!important;"
          + "border-left:4px solid var(--dsw-alias-brand-primary, #4a8cf7)!important;"
          + "border-top:1px solid rgba(74,140,247,.16)!important;"
          + "border-top:1px solid color-mix(in srgb,var(--dsw-alias-brand-primary,#4a8cf7) 16%,transparent)!important;"
          + "border-right:1px solid rgba(74,140,247,.16)!important;"
          + "border-right:1px solid color-mix(in srgb,var(--dsw-alias-brand-primary,#4a8cf7) 16%,transparent)!important;"
          + "border-bottom:1px solid rgba(74,140,247,.16)!important;"
          + "border-bottom:1px solid color-mix(in srgb,var(--dsw-alias-brand-primary,#4a8cf7) 16%,transparent)!important;"
          + "border-radius:0 9px 9px 0!important;"
          + "padding:9px 14px 10px 15px!important;margin:10px 0!important;",
        // 编号徽章：首行的 `**[n]**` 在 DOM 里是 blockquote > p > strong:first-child —— 不需要模型
        // 改写格式、也不需要额外的 DOM 标记。选择器落空时退化成普通加粗，不影响阅读。
        badge: '[class*="_markdown"] blockquote>p:first-child>strong:first-child{'
          + "display:inline-block;background:rgba(74,140,247,.13);"
          + "background:color-mix(in srgb,var(--dsw-alias-brand-primary,#4a8cf7) 13%,transparent);"
          + "color:var(--dsw-alias-brand-primary, #2f6fd0);border-radius:5px;padding:0 6px;margin-right:3px;"
          + "font-family:system-ui,sans-serif;font-weight:700;font-size:.86em;line-height:1.6;"
          + "vertical-align:1px}",
      };
      function readFontPref() {
        try {
          const v = window.localStorage.getItem(FONT_PREF_KEY);
          return v === null ? true : v !== "off";
        } catch (e) { return true; }
      }
      function writeFontPref(on) {
        try { window.localStorage.setItem(FONT_PREF_KEY, on ? "on" : "off"); } catch (e) { /* 隐私模式：忽略 */ }
      }
      function applyFontCss(on) {
        try {
          let el = document.querySelector('style[data-kb-rag="type"]');
          if (on !== true) {
            if (el !== null) { el.remove(); ownedStyleEls.delete(el); }
            return;
          }
          if (el === null) {
            el = document.createElement("style");
            el.setAttribute("data-kb-rag", "type");
            document.head.appendChild(el);
          }
          ownedStyleEls.add(el);
          el.textContent = '[class*="_markdown"] blockquote{font-family:' + CHAT_TYPE.quote
            + ";line-height:" + CHAT_TYPE.quoteLh + ";text-align:justify;" + CHAT_TYPE.card + "}"
            + CHAT_TYPE.badge;
        } catch (e) { /* 非浏览器环境：忽略 */ }
      }
      // 标题栏开关：一个「字」按钮，点一下立刻切换（不必重载插件），选择记在 localStorage。
      function FontToggle() {
        const [on, setOn] = React.useState(readFontPref());
        const title = on ? "引用块样式：论文体 + 浅底卡片（点击退回宿主默认）"
                         : "引用块样式：宿主默认（点击换成论文体 + 浅底卡片）";
        return React.createElement("button", {
          type: "button", title: title, "aria-label": title,
          onClick: function () {
            const next = !on;
            setOn(next);
            writeFontPref(next);
            applyFontCss(next);
          },
          style: {
            fontFamily: CHAT_TYPE.quote, fontSize: 12, lineHeight: "18px", padding: "0 7px",
            borderRadius: 6, cursor: "pointer",
            border: "1px solid " + (on
              ? "color-mix(in srgb,var(--dsw-alias-brand-primary,#4a9eff) 30%,transparent)"
              : "var(--dsw-alias-border-l1, rgba(128,128,128,0.4))"),
            background: on ? "color-mix(in srgb,var(--dsw-alias-brand-primary,#4a9eff) 9%,transparent)" : "transparent",
            color: on ? "var(--dsw-alias-brand-primary, #4a9eff)" : "var(--dsw-alias-label-secondary, #999)",
          },
        }, "字");
      }
      if (typeof ctx.effect === "function") ctx.effect(function () { return dropOwnedStyles; });
      applyFontCss(readFontPref());

      const accent = "var(--dsw-alias-brand-primary, #4a9eff)";
      const accentBorder = "color-mix(in srgb,var(--dsw-alias-brand-primary,#4a9eff) 30%,transparent)";
      const accentSubtle = "color-mix(in srgb,var(--dsw-alias-brand-primary,#4a9eff) 9%,transparent)";
      const muted = "var(--dsw-alias-label-secondary, #999)";
      const border = "var(--dsw-alias-border-l1, rgba(128,128,128,0.4))";
      const styles = {
        box: { margin: "8px 0", fontSize: 12, lineHeight: 1.5, fontFamily: "inherit" },
        // 调用中的工具行：蓝色高亮，和结果卡/普通工具行区分开（只在 preparing/start 用）。
        waiting: {
          background: accentSubtle,
          border: "1px solid " + accentBorder,
          borderLeft: "3px solid " + accent,
          borderRadius: 6,
          padding: "8px 10px",
          boxShadow: "0 0 0 3px rgba(74,158,255,0.06)",
        },
        head: { fontWeight: 700, fontSize: 12, color: accent, marginBottom: 6 },
        meta: { color: muted, fontSize: 11, marginBottom: 4 },
        stage: { color: muted, fontSize: 11, marginTop: 2, marginBottom: 4 },
        card: { border: "1px solid " + border, borderLeft: "3px solid " + accent, borderRadius: 6,
                padding: "8px 10px", marginBottom: 8, background: "var(--dsw-alias-bg-layer-1, transparent)" },
        src: { fontWeight: 600, fontSize: 12, wordBreak: "break-word" },
        rest: { color: muted, fontSize: 11, marginTop: 2 },
        link: { color: accent, fontSize: 11, textDecoration: "underline", cursor: "pointer" },
        // 期刊 / 年份：从灰字里拎出来（加粗 + 正常字色），一行里最先被眼睛抓到。
        strong: { fontWeight: 700, color: "var(--dsw-alias-label-primary, #1d2430)" },
        // 期刊：斜体 + 正常字色（学术引用的习惯写法），年份仍走 strong 加粗。
        journal: { fontStyle: "italic", color: "var(--dsw-alias-label-primary, #1d2430)" },
        // 「本地 PDF」按钮：长得像标题链接，点了开右侧文档预览（不是新标签页）。
        pdfLink: { background: "none", border: "none", padding: 0, margin: 0, font: "inherit",
                   fontWeight: 600, color: "inherit", cursor: "pointer", textAlign: "left",
                   textDecoration: "underline", textDecorationStyle: "dotted",
                   textUnderlineOffset: 2 },
        warn: { color: "var(--dsw-alias-state-error-primary, #c33)", fontSize: 12 },
        empty: { color: muted, fontSize: 12 },
        chip: { fontSize: 11, padding: "2px 6px", borderRadius: 999,
                border: "1px solid " + border, color: muted, cursor: "default" },
        track: { position: "relative", height: 6, borderRadius: 999, overflow: "hidden",
                 background: "rgba(128,128,128,0.22)", margin: "6px 0 4px" },
      };

      // 进度条：卡片拿不到宿主的实时百分比（那条数据在 ctx.jobs 里，客户端半边没有通道），
      // 所以只有宿主返回时那一刻的快照能给确定值；其余情况用不确定条（CSS 动画），
      // 并在文字里明确指向**会话头部「后台任务」面板** —— 那才是实时进度所在。
      let barCssReady = false;
      function ensureBarCss() {
        if (barCssReady) return;
        barCssReady = true;
        try {
          var el = document.createElement("style");
          el.setAttribute("data-kb-rag", "bar");
          el.textContent = "@keyframes kbRagBar{0%{left:-35%}100%{left:100%}}";
          document.head.appendChild(el);
          ownedStyleEls.add(el);
        } catch (e) { /* 非浏览器环境：动画缺失不影响信息 */ }
      }
      /** 进度条。pct 为数字时是确定条（0–100），否则不确定条。
       *  tone='danger' 时填充改警告色：失败的任务不能画成蓝色满格条 —— 那是"成功"的视觉语言。 */
      function Bar(props) {
        ensureBarCss();
        var pct = (props && typeof props.pct === "number" && isFinite(props.pct))
          ? Math.max(0, Math.min(100, props.pct)) : null;
        var fillColor = (props && props.tone === "danger") ? "var(--dsw-alias-state-error-primary, #c33)" : accent;
        var fill = pct === null
          ? { position: "absolute", top: 0, bottom: 0, width: "35%", background: fillColor,
              animation: "kbRagBar 1.5s ease-in-out infinite" }
          : { position: "absolute", top: 0, bottom: 0, left: 0, width: pct + "%",
              background: fillColor, transition: "width .3s linear" };
        return React.createElement("div", { style: styles.track },
          React.createElement("div", { style: fill }));
      }

      // 结构化来源：宿主 output.presentationMeta 投影出来的 payload（顶层调用才有）
      function metaSources(block) {
        const meta = block && block.meta;
        if (meta === null || typeof meta !== "object") return null;
        return Array.isArray(meta.sources) ? meta : null;
      }

      // 退回路径：从结果文本里解析来源链接。宿主渲染的格式是「1. [标题](https://doi.org/...)」，
      // 旧写法按「[1] [标题](...)」匹配，**永远匹配不上** → 没有 presentationMeta 时卡片恒显示"无命中"。
      function textSources(block) {
        const content = Array.isArray(block && block.content) ? block.content : [];
        const text = content.map(function (c) {
          return (c && c.type === "text") ? String(c.text || "") : "";
        }).join("\n");
        const re = /(\d{1,3})\s*\.?\s*\[([^\]]{2,240})\]\(([^)\s]+)\)/g;
        const items = [];
        let m = null;
        while ((m = re.exec(text)) !== null) items.push({ idx: m[1], title: m[2], href: m[3] });
        return { sources: items, text: text };
      }

      // no-hit 理由：不能无条件写「精排最高分 X」—— 3.3.0 起判"无关"的两条闸门里，
      // `missing>=1` 压根没跑精排（quick 更从来没有 floor），那样等于把"查询词库里不存在"
      // 说成"分数不够"。分档与宿主 npm-package/lib/index.js 的 noHitReason 一致，
      // 需要的 relevance_rule / missing 由宿主 sourcesMeta 投影进 block.meta。
      function noHitReason(meta) {
        const rule = meta !== null && typeof meta.relevance_rule === "string" ? meta.relevance_rule : "";
        if (rule.indexOf("missing") === 0) {
          const n = (meta.missing === null || meta.missing === undefined) ? "?" : meta.missing;
          return "查询的关键词在库内不存在（缺失 " + n + " 个实词）";
        }
        if (rule.indexOf("over_floor") === 0) {
          const lim = rule.split("<").pop().trim() || "?";
          return "精排后达到地板分的片段不足 " + lim + " 条";
        }
        const ms = meta.max_score;
        if (ms === null || ms === undefined) return "";
        const fl = meta.floor;
        return "精排最高分 " + ms + (fl === null || fl === undefined ? "" : " < 地板 " + fl);
      }

      function SourceList(props) {
        const block = props ? props.block : undefined;
        const phase = phaseOf(props);
        const waiting = phase === "start" || phase === "preparing";
        const elapsed = useElapsed(waiting);
        if (block === undefined || block === null) return React.createElement("div", null);
        if (waiting) {
          const args = argsOf(props);
          const query = String(args.query || "");
          const depth = args.depth === "deep" ? "deep" : "quick";
          const tpl = (args.answer !== null && typeof args.answer === "object") ? args.answer.template : null;
          // 阶段文案只用 args 能判断的信息，不猜进度：模板 → 生成什么；deep → 精排链路；其余 → 混合召回。
          const stage = (tpl && TEMPLATE_LABEL[tpl])
            ? "生成" + TEMPLATE_LABEL[tpl] + "…"
            : (depth === "deep" ? "深度检索：精排 + 引文链…" : "快速检索：混合召回…");
          const bits = [stage];
          if (elapsed >= 2) bits.push("已等待 " + elapsed + "s");
          return React.createElement("div", { style: Object.assign({}, styles.box, styles.waiting) },
            React.createElement("div", { style: styles.head },
              "检索中" + (query.length > 0 ? "：" + query.slice(0, 120) : "…")),
            React.createElement(Bar, { pct: null }),
            React.createElement("div", { style: styles.stage }, bits.join(" · ")),
            elapsed >= 8
              ? React.createElement("div", { style: styles.meta },
                  "首次使用会先下载本地模型（嵌入 95MB / 精排 1.1GB）；实时进度见会话头部「后台任务」面板")
              : null,
            elapsed >= 45
              ? React.createElement("div", { style: styles.meta },
                  "已超过 45 s：多半在等首次精排模型加载，或本机资源被其它任务（下载 / 入库）占满。"
                  + "要是最终报错，先用 depth=quick 或把 top_k 调小立刻重试。")
              : null,
            elapsed >= 90
              ? React.createElement("div", { style: styles.warn },
                  "接近引擎守护进程的超时上限（实测约 150 s）：超时会直接报错结束，不会一直转。")
              : null);
        }
        if (phaseOf(props) !== "result") return React.createElement("div", null);
        if (block.isError === true) {
          return React.createElement("div", { style: styles.box },
            React.createElement("div", { style: styles.warn }, "知识库检索失败"));
        }
        // 意图探针：只显示"库里有什么" + 可展开的形态提示，不把探针伪装成答案。
        const probe = (block.meta !== null && typeof block.meta === "object" && block.meta.probe === true)
          ? block.meta : null;
        if (probe !== null) {
          const kids = [];
          const bits = ["命中 " + (typeof probe.count === "number" ? probe.count : 0) + " 篇"];
          const msText = fmtMs(probe.ms);
          if (msText.length > 0) bits.push(msText);
          if (probe.cached === true) bits.push("缓存命中");
          kids.push(React.createElement("div", { key: "p0", style: styles.stage }, bits.join(" · ")));
          (Array.isArray(probe.hits) ? probe.hits : []).forEach(function (h, i) {
            kids.push(React.createElement("div", { key: "ph" + i, style: styles.rest },
              (i + 1) + ". " + String(h.title || "") + (h.year ? " · " + h.year : "")));
          });
          if (probe.count === 0) {
            kids.push(React.createElement("div", { key: "pn", style: styles.warn }, "库里没有相关资料"));
          } else {
            kids.push(React.createElement("div", { key: "pt", style: styles.meta }, "可展开：一句话 / 对比表 / 路线或综述"));
          }
          return React.createElement("div", { style: styles.box },
            React.createElement("div", { style: styles.head }, "意图探针"),
            kids);
        }
        const structured = metaSources(block);
        const parsed = structured === null ? textSources(block) : null;
        const sources = [];
        if (structured !== null) {
          structured.sources.forEach(function (s) {
            sources.push({
              idx: String(s.idx === undefined ? sources.length + 1 : s.idx),
              title: String(s.title || s.file || "(无标题)"),
              href: s.doi ? ("https://doi.org/" + s.doi) : null,
              // 期刊与年份单独留着：它们要加粗（用户一眼判断"这篇值不值得看"），
              // 其余（首作者 / §章节 / 页码）保持次要灰字。拼成一个字符串就没法区分了。
              journal: s.journal ? String(s.journal) : null,
              year: s.year ? String(s.year) : null,
              authors: s.authors ? String(s.authors).split(";")[0].trim() : null,
              section: s.section ? String(s.section) : null,
              page: s.page ? String(s.page) : null,
              path: s.path ? String(s.path) : null,
            });
          });
        } else if (parsed !== null) {
          parsed.sources.forEach(function (s) {
            sources.push({ idx: s.idx, title: s.title, href: s.href, journal: null, year: null,
                           authors: null, section: null, page: null, path: null });
          });
        }

        // 结构化数据和文本链接都拿不到：宿主没有投影卡片数据（旧宿主/静态半边），
        // 或者这个结果本来就不是来源列表。这里**不能**渲染"无命中"——
        // 那会把"卡片没数据"说成"库里没有"，是会被用户当真的错误结论。
        if (structured === null && sources.length === 0) return React.createElement("div", null);

        const children = [];
        if (structured !== null) {
          // 文本通道早就有这些数字（ms / cached / mode_used），卡片此前只显示标题；
          // 把它们放到来源上方，等待的"值不值"和"快不快"在卡片里也能读到。
          const bits = [];
          if (structured.depth === "quick" || structured.depth === "deep") bits.push(DEPTH_LABEL[structured.depth]);
          if (structured.mode_used) bits.push(MODE_LABEL[structured.mode_used] || String(structured.mode_used));
          const ms = fmtMs(structured.ms);
          if (ms.length > 0) bits.push("检索 " + ms);
          const tim = structured.timing && typeof structured.timing === "object" ? structured.timing : null;
          if (tim && typeof tim.rerank_ms === "number") bits.push("精排 " + fmtMs(tim.rerank_ms));
          if (structured.cached === true) bits.push("缓存命中");
          if (bits.length > 0) children.push(React.createElement("div", { key: "m", style: styles.stage }, bits.join(" · ")));
          // 「查了什么、库有多大、这次碰到几篇」：卡片第一眼要让人看见 kb-rag 真的在访问文献库，
          // 而不是只丢一个标题列表。检索词截 80 字，避免长 query 把卡片撑成一段。
          const looked = [];
          if (structured.kind === "verify") {
            if (typeof structured.claims === "number") looked.push("核对 " + structured.claims + " 条 claim");
            if (typeof structured.n_docs === "number") looked.push("涉及 " + structured.n_docs + " 篇原文");
          } else {
            if (structured.query) looked.push("检索：" + String(structured.query).slice(0, 80));
            if (typeof structured.library_docs === "number") looked.push("库内 " + structured.library_docs + " 篇");
            if (typeof structured.n_docs === "number") looked.push("本次访问 " + structured.n_docs + " 篇");
          }
          if (looked.length > 0) {
            children.push(React.createElement("div", { key: "lk", style: styles.meta }, looked.join(" · ")));
          }
        }
        // 首次准备：本次为什么只有关键词结果 / 精排为什么没跑 / 进度任务 id
        if (structured !== null && Array.isArray(structured.setup) && structured.setup.length > 0) {
          children.push(React.createElement("div", { key: "setup", style: Object.assign({}, styles.card, { borderLeftColor: muted }) },
            React.createElement("div", { style: styles.head }, "首次准备"),
            React.createElement(Bar, { pct: null }),
            structured.setup.map(function (t, i) {
              return React.createElement("div", { key: "st" + i, style: styles.meta },
                String(t).replace(/\*\*/g, ""));
            }),
            structured.setup_job
              ? React.createElement("div", { style: styles.meta },
                  "进度任务 " + String(structured.setup_job) + " · 实时进度见会话头部「后台任务」面板")
              : null));
        }
        const noHit = structured !== null ? structured.no_hit === true : false;
        if (noHit === true) {
          const reason = structured !== null ? noHitReason(structured) : "";
          children.push(React.createElement("div", { key: "nh", style: styles.warn },
            "库内无相关资料" + (reason ? "（" + reason + "）" : "")));
        }
        const closest = structured !== null && Array.isArray(structured.closest) ? structured.closest : [];
        if (noHit === true && closest.length > 0) {
          children.push(React.createElement("div", { key: "cl", style: styles.meta }, "库内最接近："));
          closest.slice(0, 5).forEach(function (c, i) {
            children.push(React.createElement("div", { key: "c" + i, style: styles.rest },
              "· " + String(c.title || "") + (c.year ? " · " + c.year : "")));
          });
        }
        // 宿主在 toolview 的 props 里注入 openFile（会话授权的文件导航）：它把路径送进右侧
        // 文档预览。拿不到（旧宿主 / 无该服务）就退回 DOI 链接，不硬造侧栏入口。
        const openFile = props && typeof props.openFile === "function" ? props.openFile : null;
        sources.forEach(function (s) {
          const canOpenPdf = openFile !== null && typeof s.path === "string" && s.path.length > 0;
          const bits = [];
          if (s.journal) bits.push(React.createElement("i", { key: "j", style: styles.journal }, s.journal));
          if (s.year) bits.push(React.createElement("b", { key: "y", style: styles.strong }, s.year));
          if (s.authors) bits.push(React.createElement("span", { key: "a" }, s.authors));
          if (s.section) bits.push(React.createElement("span", { key: "sc" }, "§" + s.section));
          if (s.page) bits.push(React.createElement("span", { key: "p" }, s.page));
          const rest = [];
          bits.forEach(function (node, i) {
            if (i > 0) rest.push(React.createElement("span", { key: "sep" + i }, " · "));
            rest.push(node);
          });
          children.push(React.createElement("div", { key: "s" + s.idx, style: styles.card },
            React.createElement("div", { style: styles.src },
              "[" + s.idx + "] ",
              // 本地有 PDF 时标题直接开侧栏文档预览（宿主注入的 openFile），DOI 退成右侧小链接；
              // 没有本地文件才把标题做成 DOI 网页链接。
              canOpenPdf
                ? React.createElement("button", {
                    type: "button", style: styles.pdfLink, title: "在侧栏打开本地 PDF",
                    onClick: function (ev) {
                      if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
                      try { openFile(s.path); } catch (e) { /* 宿主自己会弹失败提示 */ }
                    },
                  }, s.title)
                : (s.href
                  ? React.createElement("a", { href: s.href, target: "_blank", rel: "noreferrer", style: styles.link }, s.title)
                  : s.title),
              canOpenPdf && s.href
                ? React.createElement("span", { key: "d" }, " · ",
                    React.createElement("a", { href: s.href, target: "_blank", rel: "noreferrer", style: styles.link }, "DOI"))
                : null),
            rest.length > 0 ? React.createElement("div", { style: styles.rest }, rest) : null));
        });
        if (structured !== null && structured.verdict === "弱相关") {
          children.push(React.createElement("div", { key: "v", style: styles.meta }, "相关性偏弱：建议升级 depth=deep 再查一次"));
        }
        if (sources.length === 0 && noHit !== true) {
          children.push(React.createElement("div", { key: "e", style: styles.empty }, "无命中"));
        }
        const isVerify = structured !== null && structured.kind === "verify";
        const headText = (structured !== null && typeof structured.n_docs === "number" && structured.n_docs > 0)
          ? (isVerify
            ? "kb-rag 核对原文 · " + structured.n_docs + " 篇"
            : "kb-rag 访问文献 · " + structured.n_docs + " 篇")
          : "知识库来源";
        return React.createElement("div", { style: styles.box },
          React.createElement("div", { style: styles.head }, headText),
          children);
      }

      // ── 入库实时进度：订阅会话层后台任务（1.8.1）───────────────────────────────
      // 以前这里只有"已等待 Ns"：实时百分比在宿主的 ctx.jobs 里，客户端半边没有取数通道。
      // 现在宿主为每次入库起一个 kind=kb-ingest / kb-zotero 的任务，本卡片通过 slots 的
      // hooks 拿到同一个 store，按 sessionId 订阅 rows：
      //   { id, kind, status, progress, startedAt, finishedAt, detail }
      // progress = 宿主拼好的一行：`▰▰▱ 37% · 45/120 篇 · 3.4 篇/分 · 剩 22m · 论文A.pdf`
      // 解析成数字后画**确定**进度条；宿主没挂 jobs 服务时整块退化回"已等待 Ns"。
      const JOB_KIND = { ingest: "kb-ingest", zotero: "kb-zotero" };

      /** 宿主那行文本 → 数字。解析不到的字段留 null（卡片不猜，退化成不确定条）。 */
      function parseJobProgress(line) {
        const text = String(line || "");
        const out = { pct: null, done: null, total: null, rate: null, eta: null, current: null, finished: false };
        if (text.length === 0) return out;
        const pct = /(\d{1,3})\s*%/.exec(text);
        if (pct !== null) out.pct = Math.max(0, Math.min(100, parseInt(pct[1], 10)));
        const cnt = /(\d+)\s*\/\s*(\d+|\?)\s*篇/.exec(text);
        if (cnt !== null) {
          out.done = parseInt(cnt[1], 10);
          out.total = cnt[2] === "?" ? null : parseInt(cnt[2], 10);
        }
        const rate = /([\d.]+)\s*篇\/分/.exec(text);
        if (rate !== null) out.rate = parseFloat(rate[1]);
        const eta = /剩\s*([^\s·]+)/.exec(text);
        if (eta !== null) out.eta = eta[1];
        out.finished = text.indexOf("✓") >= 0;
        // 当前文件名 = 最后一个「·」后的片段，排除百分比/篇数/速率/ETA/失败这类结构化片段
        if (!out.finished) {
          const segs = text.split("·");
          const last = segs.length > 1 ? segs[segs.length - 1].trim() : "";
          if (last.length > 0 && !/^\d+(\.\d+)?\s*%$/.test(last) && !/^[\d?\/]+\s*篇$/.test(last)
            && !/篇\/分$/.test(last) && !/^剩\s/.test(last) && !/^✗/.test(last)) {
            out.current = last;
          }
        }
        return out;
      }

      /** 挑出这张卡片要看的任务：优先 id（结果里的 progress_job），否则取最新的在跑同类任务。 */
      function pickJob(rows, kind, preferredId) {
        if (!Array.isArray(rows) || rows.length === 0) return null;
        if (preferredId !== null && preferredId !== undefined && String(preferredId).length > 0) {
          for (let i = 0; i < rows.length; i += 1) {
            if (rows[i] !== null && rows[i] !== undefined && String(rows[i].id) === String(preferredId)) return rows[i];
          }
        }
        let best = null;
        for (let i = 0; i < rows.length; i += 1) {
          const row = rows[i];
          if (row === null || typeof row !== "object" || String(row.kind) !== kind) continue;
          if (row.status !== "running" && row.status !== "stopping") continue;
          if (best === null || (Number(row.startedAt) || 0) >= (Number(best.startedAt) || 0)) best = row;
        }
        return best;
      }

      function isJobLive(job) {
        return job !== null && job !== undefined && (job.status === "running" || job.status === "stopping");
      }

      function fmtSecs(ms) {
        const total = Math.max(0, Math.round((Number(ms) || 0) / 1000));
        if (total < 60) return total + "s";
        const m = Math.floor(total / 60);
        const s = total % 60;
        if (m < 60) return m + "m" + (s > 0 ? String(s).padStart(2, "0") + "s" : "");
        return Math.floor(m / 60) + "h" + String(m % 60).padStart(2, "0") + "m";
      }

      /**
       * 订阅会话层任务行。
       * 宿主把 `hooks: { jobs: ctx.jobs.state }` 变成一个选择器 hook（props.useJobs）；
       * 拿不到（旧宿主 / 静态半边没挂 jobs）时返回 undefined —— 卡片退回"已等待 Ns"。
       */
      function useJobRows(props) {
        const useJobs = (props !== null && props !== undefined && typeof props.useJobs === "function")
          ? props.useJobs : null;
        const sid = (props !== null && props !== undefined && typeof props.sessionId === "string")
          ? props.sessionId : "";
        // 始终调用同一个函数位：选择是稳定的（useJobs 的身份在整个插槽条目生命周期内不变），
        // 所以 hooks 顺序不会在两次渲染之间变化。
        const reader = useJobs !== null ? useJobs : function () { return undefined; };
        return reader(function (state) {
          return (state !== null && state !== undefined && state.rows) ? state.rows[sid] : undefined;
        });
      }

      /** 终态判定：只有 completed 才算"完成"。failed 必须显式画失败，不能用满格条冒充成功。 */
      function jobFailedOf(job) {
        return job !== null && job !== undefined && String(job.status) === "failed";
      }
      /** 失败原因一行：宿主把消息体写在 detail（也兼容最后一行 progress），去掉 ✗ 前缀再截断。 */
      function jobReasonOf(job) {
        const raw = String((job && (job.detail || job.progress)) || "");
        const first = raw.split("\n").map(function (s) { return s.trim(); })
          .filter(function (s) { return s.length > 0; })[0] || "";
        return first.replace(/^✗\s*/, "").trim().slice(0, 200);
      }

      /** 任务行 → 实时卡片：进度条 + 篇数/速率/ETA + 当前文件；任务结束时显示终态。 */
      function JobProgressCard(props) {
        const job = props.job;
        const info = parseJobProgress(job.progress);
        const live = isJobLive(job);
        const failed = jobFailedOf(job);
        const startedAt = Number(job.startedAt) || 0;
        const bits = [];
        if (info.done !== null) bits.push(info.done + "/" + (info.total === null ? "?" : info.total) + " 篇");
        if (info.rate !== null) bits.push(info.rate.toFixed(1) + " 篇/分");
        if (info.eta !== null) bits.push("剩 " + info.eta);
        if (startedAt > 0) {
          const until = live ? Date.now() : (Number(job.finishedAt) || Date.now());
          bits.push((live ? "已用 " : "用时 ") + fmtSecs(until - startedAt));
        }
        // 失败时进度条停在"最后已知百分比"，没有就 0%：满格条会被读成"跑完了/成功了"。
        const barPct = live ? info.pct : (failed ? (info.pct === null ? 0 : Math.min(info.pct, 99)) : 100);
        const kids = [];
        kids.push(React.createElement("div", { key: "h", style: styles.head },
          String(props.title) + (failed ? " · 失败" : "")));
        kids.push(React.createElement(Bar, { key: "b", pct: barPct, tone: failed ? "danger" : null }));
        kids.push(React.createElement("div", { key: "s", style: styles.stage },
          bits.join(" · ") || (live ? (String(job.progress || "") || "准备中…") : (failed ? "失败" : String(job.detail || "已完成")))));
        // 失败时不写「当前：<文件>」：那行是解析"进行中"进度得来的，失败消息会被当成文件名。
        if (info.current && failed !== true) {
          kids.push(React.createElement("div", { key: "c", style: styles.meta }, "当前：" + info.current));
        }
        if (failed) {
          // 有原因就写一行原因（宿主 detail 里就是那条错误），没有就只留"失败"这个结论。
          const reason = jobReasonOf(job);
          if (reason.length > 0) kids.push(React.createElement("div", { key: "f", style: styles.warn }, "失败：" + reason));
        }
        if (!live && !failed && job.detail && bits.length > 0) {
          kids.push(React.createElement("div", { key: "d", style: styles.meta }, String(job.detail)));
        }
        if (props.note) kids.push(React.createElement("div", { key: "n", style: styles.meta }, props.note));
        return React.createElement("div", { style: Object.assign({}, styles.box, live ? styles.waiting : {}) }, kids);
      }

      // kb_ingest / kb_zotero：这两个调用动辄分钟级（或转后台）。卡片三件事：
      //   ① 调用中 + 返回后都在看同一个会话层任务（kind=kb-ingest / kb-zotero）→ 实时进度条；
      //   ② 没有任务时退回旧行为（计时器 + 不确定条），不猜进度；
      //   ③ 结果阶段照常显示 totals / job_id / 首次准备提示。
      function IngestCard(props) {
        const block = props ? props.block : undefined;
        const kind = props && props.kind === "zotero" ? "zotero" : "ingest";
        const phase = phaseOf(props);
        const waiting = phase === "start" || phase === "preparing";
        // 会话层任务（宿主 1.8.1 起每次入库都会起一个）：实时百分比来自这里。
        // 拿不到任务就完全退回旧行为（计时器 + 不确定条），不猜进度。
        const jobRows = useJobRows(props);
        // 本卡片自己打开会话任务流：会话面板没展开时，ui-jobs 的 activity 未必已经订阅
        // 当前 session，只读 props.useJobs 会一直拿到空 rows。显式 watchRows 并在卸载时释放。
        const watchRows = (props !== null && props !== undefined && typeof props.watchRows === "function")
          ? props.watchRows : null;
        React.useEffect(function () {
          if (watchRows === null) return undefined;
          let dispose;
          try { dispose = watchRows(); } catch (e) { return undefined; }
          return typeof dispose === "function" ? dispose : undefined;
        }, [watchRows]);
        const metaNow = (block !== undefined && block !== null && block.meta !== null && typeof block.meta === "object")
          ? block.meta : null;
        const job = pickJob(jobRows, JOB_KIND[kind], metaNow !== null ? metaNow.progress_job : null);
        const jobLive = isJobLive(job);
        // 任务在跑时也每秒重渲染一次：引擎卡在冷加载（模型/首篇解析）时进度行不更新，
        // 但"已用 1m20s"要继续走，用户才知道没死。
        const elapsed = useElapsed(waiting || jobLive);
        if (block === undefined || block === null) return React.createElement("div", null);
        if (waiting) {
          const args = argsOf(props);
          const paths = Array.isArray(args.paths) ? args.paths : [];
          const flags = [];
          if (args.rebuild === true) flags.push("全量重灌");
          if (args.metadata_only === true) flags.push("只刷新元数据");
          if (args.force === true) flags.push("强制重解析");
          if (args.dry_run === true) flags.push("预演");
          const title = kind === "zotero" ? "Zotero 迁移中"
            : (args.rebuild === true ? "重灌中" : (args.metadata_only === true ? "元数据刷新中" : "入库中"));
          if (job !== null) {
            return React.createElement(JobProgressCard, {
              job: job,
              // 失败时不写「收尾中」的尾巴（卡片 head 已经补了「· 失败」，两句叠起来自相矛盾）
              title: title + (jobLive || jobFailedOf(job) ? "" : " · 收尾中"),
              note: null,
            });
          }
          const bits = [];
          if (paths.length > 0) {
            const names = paths.slice(0, 2).map(baseName).filter(Boolean).join("、");
            bits.push(paths.length + " 个路径" + (names.length > 0 ? "：" + names + (paths.length > 2 ? " 等" : "") : ""));
          } else if (args.rebuild === true) {
            bits.push("库内全部文档");
          } else if (kind === "zotero") {
            bits.push("扫描 Zotero 库");
          }
          flags.forEach(function (f) { bits.push(f); });
          if (elapsed >= 2) bits.push("已等待 " + elapsed + "s");
          return React.createElement("div", { style: Object.assign({}, styles.box, styles.waiting) },
            React.createElement("div", { style: styles.head }, title),
            React.createElement(Bar, { pct: null }),
            React.createElement("div", { style: styles.stage }, bits.join(" · ") || "准备中…"),
            elapsed >= 8
              ? React.createElement("div", { style: styles.meta },
                  "首次入库最慢：模型冷加载 + 建向量。进度条要宿主挂上会话层任务（jobs 服务）才会出现；"
                  + "模型下载的进度在会话头部「后台任务」面板")
              : null);
        }
        if (phaseOf(props) !== "result") return React.createElement("div", null);
        if (block.isError === true) {
          return React.createElement("div", { style: styles.box },
            React.createElement("div", { style: styles.warn }, "入库失败"));
        }
        const meta = (block.meta !== null && typeof block.meta === "object") ? block.meta : null;
        // 没有结构化投影（旧宿主）：不另造卡片，结果文本里已经有完整的入库统计。
        if (meta === null) return React.createElement("div", null);

        // 首次准备：入库被门挡住（模型没下载）时，卡片要说清"下一步会发生什么"。
        if (meta.setup_required === true) {
          const kids = [];
          kids.push(React.createElement("div", { style: styles.head },
            meta.setup_deferred === true ? "首次准备 · 本次没有入库" : "首次准备 · 正在下载本地模型"));
          kids.push(React.createElement(Bar, { pct: null }));
          if (meta.note) {
            kids.push(React.createElement("div", { style: styles.stage }, String(meta.note)));
          }
          if (meta.progress_job) {
            kids.push(React.createElement("div", { style: styles.meta },
              "进度任务 " + String(meta.progress_job) + " · 下载进度见会话头部「后台任务」面板"));
          }
          return React.createElement("div", { style: Object.assign({}, styles.box, styles.waiting) }, kids);
        }
        const rows = [];
        let title = "";
        if (meta.background === true) {
          // 后台任务还在跑：能对上会话层任务就画实时进度条（同一份数据，头部面板也有）。
          if (job !== null) {
            return React.createElement(JobProgressCard, {
              job: job,
              title: "已转入后台" + (meta.job_id ? " · job_id " + String(meta.job_id) : ""),
              note: "会话头部「后台任务」面板可展开看逐篇明细；结果用 kb_status(job_id) 取",
            });
          }
          title = "已转入后台" + (meta.job_id ? " · job_id " + String(meta.job_id) : "");
          rows.push("待处理 " + (typeof meta.pending_files === "number" ? meta.pending_files : "?")
            + " 篇 · 实时进度见会话头部「后台任务」面板（可展开看逐篇明细）");
        } else if (meta.dry_run === true) {
          title = "Zotero 预演 · 候选 " + (typeof meta.candidates === "number" ? meta.candidates : "?") + " 篇";
          rows.push("未写入库；去掉 dry_run 才会真正迁移");
        } else if (meta.mode === "metadata_only") {
          title = "元数据刷新完成 · 已刷新 " + (meta.meta_updated || 0) + " 篇";
          rows.push("其中 " + (meta.meta_changed || 0) + " 篇有变化"
            + (typeof meta.ms === "number" ? " · " + fmtMs(meta.ms) : ""));
        } else {
          title = (kind === "zotero" ? "迁移完成" : "入库完成") + " · 新增 " + (meta.added || 0) + " / 更新 " + (meta.updated || 0)
            + " / 跳过 " + (meta.skipped || 0) + (meta.duplicates ? " / 重复 " + meta.duplicates : "");
          const bits = [];
          const ms = fmtMs(meta.ms);
          if (ms.length > 0) bits.push(ms);
          if (typeof meta.chunks === "number") bits.push(meta.chunks + " 块 / " + (meta.vectors || 0) + " 向量");
          if (bits.length > 0) rows.push(bits.join(" · "));
        }
        const children = rows.map(function (t, i) {
          return React.createElement("div", { key: "r" + i, style: styles.stage }, t);
        });
        if (meta.background === true) children.unshift(React.createElement(Bar, { key: "bar", pct: null }));
        if (meta.errors > 0) {
          children.push(React.createElement("div", { key: "err", style: styles.warn },
            "失败 " + meta.errors + " 篇（明细见结果文本）"));
        }
        return React.createElement("div", { style: styles.box },
          React.createElement("div", { style: styles.head }, title),
          children);
      }
      // 会话标题栏指示条：显示本会话的**实时**状态（范围/工具数）。深度不是会话状态，不显示。
      //
      // 数据走 Package 私有通道 host.call ⇄ 宿主 harness.handle("kb-state")。
      // 该通道**只存在于动态沙箱**（harness 是沙箱全局）。静态半边（本文件所在的 npm 形态）
      // 没有这条通道，所以这里必须做能力检测并退化为静态 "kb" —— 同一份源码两种形态都能跑，
      // 静态半边要拿到实时状态，需要先把会话状态改成可投影的事件溯源（见 mcp-server/README.md 之外的
      // docs 说明），那是独立的架构改动，不在本次范围内。
      // 退化时的字面量刻意做了区分，便于一眼看出卡在哪一步：
      //   "kb"                       通道不存在（静态半边，或宿主没注册 handler）
      //   "kb !"                     调用了但失败
      //   "kb · ?"                   通道通了但拿不到 sessionId（指示条没收到 props）
      //   "kb · kb · deep · 10/10"   正常
      function KbChip(props) {
        const sid = (props !== null && props !== undefined && typeof props.sessionId === "string")
          ? props.sessionId : "";
        const [st, setSt] = React.useState(null);
        const [bad, setBad] = React.useState(false);
        const [busy, setBusy] = React.useState(false);
        const hasChannel = (typeof host !== "undefined" && host !== null && typeof host.call === "function");
        // 点击 → 唤起宿主侧与"会话开场"同一套询问（范围/陈旧数据），
        // 返回值就是询问后的新状态，直接拿来刷新胶囊。静态半边没有通道 → clickable=false，不可点。
        const onClick = function () {
          if (!hasChannel || busy === true) return;
          setBusy(true);
          Promise.resolve(host.call("kb-menu", { sessionId: sid })).then(function (v) {
            if (v !== null && typeof v === "object") { setSt(v); setBad(false); }
            setBusy(false);
          }, function () { setBad(true); setBusy(false); });
        };
        React.useEffect(function () {
          let alive = true;
          if (!hasChannel) return function () { alive = false; };
          Promise.resolve(host.call("kb-state", { sessionId: sid })).then(function (v) {
            if (!alive) return;
            if (v !== null && typeof v === "object") setSt(v);
            else setBad(true);
          }, function () { if (alive) setBad(true); });
          return function () { alive = false; };
        }, [sid]);

        let label = "kb-rag";
        let detail = "（状态通道不可用）";
        if (bad) {
          label = "kb-rag !";
          detail = "（取状态失败）";
        } else if (st !== null) {
          // 分母跟宿主的 TOTAL_TOOLS 一致（1.7.0 = 15，含 kb_web / kb_figures / kb_queue / kb_library）：
          // 半关闭/硬关闭时这里显示的是"当前已注册 / 应有总数"。客户端是独立 bundle，读不到宿主常量，
          // 所以在本地声明一份 —— 改工具数时两处一起改（宿主 TOTAL_TOOLS 与这里）。
          const tools = (typeof st.tools === "number" ? st.tools : "?") + "/" + TOTAL_TOOLS;
          if (st.enabled === false) {
            // 关闭态必须仍然是"可点的入口"：文案直接写出动作（动态半边可点；静态半边退化后仅作状态显示）
            label = "kb-rag 已关闭 · 点击开启";
            detail = "已关闭（不检索、也不拉引擎）。点这个胶囊即可重新开启";
          } else if (sid === "") {
            label = "kb-rag ?";
            detail = "（拿不到 sessionId，显示的是默认值）";
          } else {
            // 范围只在非默认时出现：默认的 kb 与产品名 kb-rag 语义重复
            const scopePart = (st.scope === "kb") ? "" : (String(st.scope) + " ");
            label = "kb-rag " + scopePart + tools;
            detail = "范围 " + st.scope + " · 纪律 " + st.diligence + " · 工具 " + tools;
          }
        }
        const clickable = hasChannel;
        // 关闭态用警示色，让"这里可以点回来"一眼可见
        const closed = (bad !== true && st !== null && st.enabled === false);
        const closedColor = "var(--dsw-alias-state-error-primary, #c33)";
        const chipStyle = clickable
          ? { fontSize: 11, padding: "2px 6px", borderRadius: 999,
              border: "1px solid " + (closed ? closedColor : border),
              color: closed ? closedColor : muted,
              cursor: "pointer" }
          : styles.chip;
        return React.createElement("div", {
          style: chipStyle,
          onClick: clickable ? onClick : undefined,
          title: "kb-rag " + detail
            + (clickable ? "。**点击可改范围/深度**" : "")
            + "。命令：/kb status · /kb kb|both|web · /kb quick|deep · "
            + "/kb thorough|normal · /kb off [hard|search] · /kb on · /kb policy",
        }, busy === true ? label + " …" : label);
      }

      // 会话层任务源：可选服务。ctx.get('jobs') 是可选查询，**不能**写进 inject ——
      // 服务未注册时 cordis 会把整个客户端半边 park，四张卡片一起消失；
      // 拿不到就退化成"没有进度条"（旧宿主 / 未挂 jobs 的 preset）。
      // 惰性探测：动态沙箱里 apply() 可能跑得比服务就绪更早 —— 每次注入时再问一次，
      // 拿到就缓存（同一个 ctx.jobs 实例），拿不到就返回空注入面（卡片退回计时器）。
      // 注意必须返回 {} 而不是 undefined：0.3 的 renderer 直接读 face['hooks']。
      let jobFeedCache = null;
      function jobServiceNow() {
        if (jobFeedCache !== null) return jobFeedCache;
        const jobs = ctx.get("jobs");
        if (jobs === undefined || jobs === null || typeof jobs.watchRows !== "function") return undefined;
        const state = jobs.state;
        if (state === undefined || state === null || typeof state.subscribe !== "function") return undefined;
        jobFeedCache = jobs;
        return jobs;
      }
      const jobInjectCache = {};
      /** 插槽注入面：hooks.jobs → props.useJobs（宿主把它变成选择器 hook），watchRows → 打开会话任务列表流。 */
      function jobInject(sessionId) {
        const jobs = jobServiceNow();
        if (jobs === undefined) return {};
        const key = String(sessionId || "");
        const hit = jobInjectCache[key];
        if (hit !== undefined) return hit;
        const face = {
          hooks: { jobs: jobs.state },
          watchRows: function () { return jobs.watchRows(key); },
        };
        jobInjectCache[key] = face;
        return face;
      }

      // kind 必须在组件外层定好：把它塞进 props 再 createElement，IngestCard 才能对两个工具复用同一套 hooks。
      const zoteroView = function (props) {
        return React.createElement(IngestCard, { block: props ? props.block : undefined, kind: "zotero" });
      };

      slots.inject("tool.call.toolview", () => slots.register(
        { name: "tool.call.toolview", key: "kb_rag" },
        (props) => React.createElement(SourceList, props),
      ));
      slots.inject("tool.call.toolview", () => slots.register(
        { name: "tool.call.toolview", key: "kb_search" },
        (props) => React.createElement(SourceList, props),
      ));
      slots.inject("tool.call.toolview", () => slots.register(
        { name: "tool.call.toolview", key: "kb_ingest", inject: jobInject },
        (props) => React.createElement(IngestCard, props),
      ));
      slots.inject("tool.call.toolview", () => slots.register(
        { name: "tool.call.toolview", key: "kb_zotero", inject: jobInject },
        zoteroView,
      ));
      slots.inject("conversation.session.header.actions", () => slots.register(
        { name: "conversation.session.header.actions", id: "kb-rag-chip", order: 90, label: "kb" },
        (props) => React.createElement(KbChip, props),
      ));
      slots.inject("conversation.session.header.actions", () => slots.register(
        { name: "conversation.session.header.actions", id: "kb-rag-font", order: 91, label: "font" },
        () => React.createElement(FontToggle, null),
      ));
    }

    exports.apply = apply;
    exports.inject = inject;
    return module.exports;
  },
});

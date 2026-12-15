// agents/lib/ui.mjs — 终端输出 + 结果汇总层。
//
// 为什么单独一层：
//  1) `--json` 要求**全程静默、最后只吐一个 JSON 对象**。只要中途有任何 console.log 混进
//     stdout，CI 里 `node agents/install.mjs --json | jq .` 立刻炸。所以所有人类可读输出都
//     必须先经过这里，由 json 开关统一压掉。
//  2) 人类模式要能看出"卡在哪一步"：pip install 可能跑几十秒，只在结束时打印一行会让人以为
//     进程挂了。所以 step 开始时先打 "• 名称"，结束时在同一行下方补 "✓/✗ 详情 · 耗时"。
//  3) 步骤数据（name/status/detail/ms/commands）与渲染分离：结果对象与终端外观解耦，
//     以后换成富文本渲染也不用改编排逻辑。
import process from "node:process";

/** 步骤符号：✓ 成功 / • 进行中·跳过·警告 / ✗ 失败 / → 下一步提示。 */
const SYM = { ok: "✓", do: "•", fail: "✗", arrow: "→" };

const ANSI = { dim: 2, bold: 1, red: 31, green: 32, yellow: 33, cyan: 36 };

/** 颜色只在真 TTY 上开：管道/CI 里混入 ANSI 会污染日志与 JSON 解析。 */
function colorEnabled(json) {
  if (json) return false;
  if (process.env.NO_COLOR != null) return false;
  if (process.env.FORCE_COLOR === "0") return false;
  return Boolean(process.env.FORCE_COLOR) || Boolean(process.stdout.isTTY);
}

function fmtMs(ms) {
  if (!Number.isFinite(ms) || ms < 0) return "";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

class StepHandle {
  constructor(ui, name, opts = {}) {
    this.ui = ui;
    this.record = { name, status: "running", detail: "", ms: 0, commands: [] };
    this.record.quietStart = Boolean(opts.quietStart);
    this.startedAt = Date.now();
    this.closed = false;
    ui.steps.push(this.record);
    // quietStart：doctor/--list 这类"结果先算好"的检查项，不要先打一行"• 名称"再打结果。
    if (!ui.json && !opts.quietStart) process.stdout.write(`  ${ui.paint(ANSI.cyan, SYM.do)} ${name}\n`);
  }

  /** 记录一条实际执行的命令：人类模式原样打印，json 模式只进结果对象。
   *  quiet=true 时只进 JSON（内部探测命令，如 python -c import mcp，不必刷屏）。 */
  command(line, opts = {}) {
    const text = String(line);
    this.record.commands.push(text);
    this.ui.commands.push(text);
    if (!this.ui.json && !opts.quiet) process.stdout.write(`      ${this.ui.paint(ANSI.dim, `$ ${text}`)}\n`);
    return this;
  }

  /** 额外说明行（人类模式缩进显示；json 进 step.notes）。 */
  note(text) {
    const item = String(text);
    (this.record.notes ||= []).push(item);
    if (!this.ui.json) process.stdout.write(`      ${this.ui.paint(ANSI.dim, item)}\n`);
    return this;
  }

  /** 给步骤 JSON 挂结构化元数据（files 策略的 action/kind/target 就靠这个进结果）。 */
  meta(extra) {
    if (extra && typeof extra === "object") Object.assign(this.record, extra);
    return this;
  }

  ok(detail) { return this._close("ok", detail); }
  warn(detail) { return this._close("warn", detail); }
  skip(detail) { return this._close("skip", detail); }
  planned(detail) { return this._close("planned", detail); }
  fail(detail, hint) { return this._close("fail", detail, hint); }

  _close(status, detail, hint) {
    if (this.closed) return this;
    this.closed = true;
    this.record.status = status;
    this.record.detail = detail == null ? "" : String(detail);
    this.record.ms = Date.now() - this.startedAt;
    if (hint) this.record.hint = String(hint);
    if (status === "warn") this.ui.warnings.push(this.record.name ? `${this.record.name}: ${this.record.detail}` : this.record.detail);
    if (status === "fail" && hint) this.ui.hints.push(String(hint));
    this.ui._renderStep(this.record);
    return this;
  }
}

export class Ui {
  constructor(opts = {}) {
    this.json = Boolean(opts.json);
    this.dryRun = Boolean(opts.dryRun);
    this.mode = opts.mode || "install";
    this.agent = opts.agent || null;
    this.color = colorEnabled(this.json);
    this.steps = [];
    this.warnings = [];
    this.hints = [];
    this.commands = [];
    this.nextSteps = [];
    this.notes = [];
    this.startedAt = Date.now();
  }

  paint(code, text) {
    return this.color ? `\u001b[${code}m${text}\u001b[0m` : String(text);
  }

  /** 横幅（人类模式）。 */
  head(title, subtitle = "") {
    if (this.json) return this;
    const bar = "─".repeat(Math.max(12, Math.min(64, String(title).length + subtitle.length + 8)));
    process.stdout.write(`\n${this.paint(ANSI.cyan, bar)}\n`);
    process.stdout.write(`${this.paint(ANSI.bold, title)}${subtitle ? this.paint(ANSI.dim, `  ${subtitle}`) : ""}\n`);
    process.stdout.write(`${this.paint(ANSI.cyan, bar)}\n`);
    return this;
  }

  note(text) {
    this.notes.push(String(text));
    if (!this.json) process.stdout.write(`${this.paint(ANSI.dim, text)}\n`);
    return this;
  }

  /** 全局警告：进 warnings[]，人类模式打黄色 • 行。 */
  warn(text) {
    const msg = String(text);
    this.warnings.push(msg);
    if (!this.json) process.stdout.write(`  ${this.paint(ANSI.yellow, SYM.do)} ${msg}\n`);
    return this;
  }

  /** 没有绑定具体 step 的命令记录（例如 plan 阶段一次性打印将要执行的命令）。 */
  command(line) {
    const text = String(line);
    this.commands.push(text);
    if (!this.json) process.stdout.write(`      ${this.paint(ANSI.dim, `$ ${text}`)}\n`);
    return this;
  }

  step(name) {
    return new StepHandle(this, name);
  }

  /** doctor 这类"检查项已算好"的场景：直接落一条已完成步骤（不先打进行中行）。 */
  check(name, status, detail, hint) {
    const step = new StepHandle(this, name, { quietStart: true });
    return step._close(status, detail, hint);
  }

  next(lines) {
    for (const line of [].concat(lines || [])) if (line) this.nextSteps.push(String(line));
    return this;
  }

  _renderStep(rec) {
    if (this.json) return;
    const style = {
      ok: [SYM.ok, ANSI.green],
      warn: [SYM.do, ANSI.yellow],
      fail: [SYM.fail, ANSI.red],
      skip: [SYM.ok, ANSI.dim],
      planned: [SYM.do, ANSI.cyan],
      running: [SYM.do, ANSI.cyan],
    }[rec.status] || [SYM.do, 0];
    const body = rec.quietStart && rec.detail ? `${rec.name}: ${rec.detail}` : (rec.detail || rec.name);
    const timing = rec.ms ? this.paint(ANSI.dim, ` · ${fmtMs(rec.ms)}`) : "";
    process.stdout.write(`    ${this.paint(style[1], style[0])} ${body}${timing}\n`);
    if (rec.hint) process.stdout.write(`      ${this.paint(ANSI.yellow, SYM.arrow)} ${rec.hint}\n`);
  }

  /** 汇总：json 模式输出唯一 JSON；人类模式打印结果块 + 下一步。 */
  finish({ ok = true, agent = this.agent, paths = {}, versions = {}, extra = {} } = {}) {
    const elapsedMs = Date.now() - this.startedAt;
    const result = {
      ok: Boolean(ok),
      agent,
      mode: this.mode,
      dryRun: this.dryRun,
      steps: this.steps,
      warnings: this.warnings,
      paths,
      versions,
      next: this.nextSteps,
      commands: this.commands,
      elapsedMs,
      ...extra,
    };
    if (this.json) {
      process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
      return result;
    }
    const failed = this.steps.filter((s) => s.status === "fail");
    const mark = ok ? this.paint(ANSI.green, SYM.ok) : this.paint(ANSI.red, SYM.fail);
    const label = ok
      ? { "dry-run": "计划就绪（未写入任何文件、未执行宿主命令）", doctor: "体检结束", uninstall: "卸载完成", list: "适配器清单" }[this.mode] || "完成"
      : { "dry-run": "计划发现问题", doctor: "体检发现问题", uninstall: "卸载未完成", list: "读取失败" }[this.mode] || "失败";
    process.stdout.write(`\n${mark} ${label} · ${this.steps.length} 步 · ${fmtMs(elapsedMs)}\n`);
    const pathLines = Object.entries(paths).filter(([, v]) => typeof v === "string" && v);
    if (pathLines.length) {
      for (const [k, v] of pathLines) process.stdout.write(`  ${this.paint(ANSI.dim, `${k}:`)} ${v}\n`);
    }
    for (const line of this.nextSteps) process.stdout.write(`  ${this.paint(ANSI.cyan, SYM.arrow)} ${line}\n`);
    if (!ok && failed.length) {
      process.stdout.write(`  ${this.paint(ANSI.red, "失败步骤:")} ${failed.map((s) => s.name).join("、")}\n`);
    }
    return result;
  }
}

export function createUi(opts = {}) {
  return new Ui(opts);
}

export { SYM, fmtMs };

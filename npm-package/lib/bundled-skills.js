// kb-rag 随包技能：DSH runtime skill provider。
//
// 为什么要有这一层：DSH 桌面「设置 → 插件 → 添加插件」只安装 npm 包本身，不会运行
// install.ps1 的第 5.5/6 步，因此 <DSH_HOME>/skills 里可能一份技能都没有。新用户装完
// 插件第一次提问时，技能目录为空，模型不可能主动调用 skill。
//
// 这里把包内 skills/ 通过 DSH 的 skills 服务注册成 bundled provider：
//   · 只要插件装载，技能就进入会话技能目录，无需再跑一次安装器；
//   · rank 取 DSH 的 bundled 档（600），低于用户目录 user-dsh 的 400，
//     所以 <DSH_HOME>/skills 里用户改过的副本仍然优先（本地修改不会被覆盖）；
//   · 技能内容以插件包内的文件为真源，get() 时去掉 YAML frontmatter，只返回正文。
//
// 同时定义首轮系统提示：让模型在用户没有提到 skill 的情况下，也先调用 00-index 路由表。
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const BUNDLED_SKILLS_DIR = fileURLToPath(new URL("../skills/", import.meta.url));
export const BUNDLED_SKILLS_PROVIDER = "kb-rag-bundled";
// 与 DSH 的 BUNDLED_SKILL_RANK 对齐；必须大于 user-dsh(400)，用户自己的副本才会胜出。
export const BUNDLED_SKILLS_RANK = 600;
export const SKILLS_SECTION_NAME = "plugin:kb-rag:skills";
export const SKILLS_SECTION_ORDER = 3050;

// 这段文本会作为 systemPrompt.section 在每一次模型调用前出现（不是等第一次工具调用
// 后才追加的 result 提示）。目的是让新用户首轮、用户未提 skill 时，模型也会调用 00-index。
export const SKILLS_FIRST_PROMPT = [
  "**kb-rag 技能路由（首轮必做）**：本地文献库的技能随 kb-rag 插件提供。",
  "只要当前请求涉及本地文献库或论文流程（安装或配置、检索或问答、入库、Zotero 同步、下载论文、插图、引用验收、排障），"
    + "在调用任何 kb_* 工具或直接作答之前，必须先调用 `skill` 工具并传入 `name: \"00-index\"`；"
    + "拿到 00-index 后按它的路由再加载需要的专题 skill。",
  "即使使用者没有提到 skill 或技能名，也必须先做这一步；只有与 kb-rag 完全无关的话题才跳过。"
    + "本会话已经加载过 00-index 就不要再重复调用。",
].join("\n");

const SKILL_NAME = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const INVOCATION = { modelInvocable: true, userInvocable: true };

/** 把 YAML 块标量（> / >- / | / |-）的行拼成字符串。 */
function joinBlock(lines, folded) {
  const clean = lines.map((line) => line.replace(/^\s+/, "").replace(/\s+$/, ""));
  if (folded) return clean.join(" ").replace(/\s+/g, " ").trim();
  return clean.join("\n").trim();
}

/** 只解析技能需要的 frontmatter 字段：name / description / whenToUse。
 *  不引入依赖；包内 15 份技能只用到单行标量、引号和 >- 折叠块。 */
export function parseFrontmatter(raw) {
  const text = String(raw == null ? "" : raw).replace(/^\uFEFF/, "");
  const lines = text.split(/\r?\n/);
  if (lines.length === 0 || lines[0].trim() !== "---") return { meta: {}, content: text };
  let end = -1;
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i].trim() === "---") { end = i; break; }
  }
  if (end < 0) return { meta: {}, content: text };

  const meta = {};
  for (let i = 1; i < end; i += 1) {
    const line = lines[i];
    if (line.trim() === "" || /^\s/.test(line)) continue;
    const match = /^([A-Za-z0-9_-]+):\s*(.*)$/.exec(line);
    if (!match) continue;
    const key = match[1];
    let value = match[2].trim();
    const block = /^([>|])([-+])?$/.exec(value);
    if (block) {
      const folded = block[1] === ">";
      const rest = [];
      let j = i + 1;
      while (j < end) {
        if (lines[j].trim() === "") { rest.push(""); j += 1; continue; }
        if (!/^\s/.test(lines[j])) break;
        rest.push(lines[j]);
        j += 1;
      }
      value = joinBlock(rest, folded);
      i = j - 1;
    } else if (value.length >= 2
      && ((value.startsWith("\"") && value.endsWith("\"")) || (value.startsWith("'") && value.endsWith("'")))) {
      value = value.slice(1, -1);
    }
    meta[key] = value;
  }
  return { meta, content: lines.slice(end + 1).join("\n").replace(/^\n+/, "") };
}

function listSkillFiles(skillsDir) {
  if (!skillsDir || !existsSync(skillsDir)) return [];
  let entries;
  try { entries = readdirSync(skillsDir, { withFileTypes: true }); } catch { return []; }
  const files = [];
  for (const entry of entries) {
    const full = join(skillsDir, entry.name);
    if (entry.isFile() && entry.name.toLowerCase().endsWith(".md")) {
      files.push({ file: full, directory: skillsDir });
    } else if (entry.isDirectory()) {
      const skillFile = join(full, "SKILL.md");
      if (existsSync(skillFile)) files.push({ file: skillFile, directory: full });
    }
  }
  return files;
}

/** 扫描一个 skills 目录，返回 DSH SkillCandidate 形状的数组。 */
export function scanBundledSkills(skillsDir = BUNDLED_SKILLS_DIR, providerName = BUNDLED_SKILLS_PROVIDER) {
  const root = resolve(skillsDir);
  const seen = new Set();
  const out = [];
  for (const entry of listSkillFiles(root)) {
    let raw;
    try { raw = readFileSync(entry.file, "utf8"); } catch { continue; }
    const { meta } = parseFrontmatter(raw);
    const name = String(meta.name || "").trim();
    const description = String(meta.description || "").trim();
    if (!SKILL_NAME.test(name) || description.length === 0 || seen.has(name)) continue;
    seen.add(name);
    const whenToUse = String(meta.whenToUse || "").trim();
    out.push({
      name,
      description,
      ...(whenToUse ? { whenToUse } : {}),
      invocation: INVOCATION,
      provider: providerName,
      source: "bundled",
      rank: BUNDLED_SKILLS_RANK,
      locator: { path: entry.file },
      resourceBase: { kind: "directory", path: entry.directory },
    });
  }
  out.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  return out;
}

/**
 * 创建 DSH skills 服务可用的 provider。
 * list() 返回候选摘要；get() 才读正文，符合 DSH 按需加载的约定。
 */
export function createBundledSkillProvider(skillsDir = BUNDLED_SKILLS_DIR, providerName = BUNDLED_SKILLS_PROVIDER) {
  const candidates = scanBundledSkills(skillsDir, providerName);
  const byName = new Map(candidates.map((candidate) => [candidate.name, candidate]));
  return {
    name: providerName,
    list: () => Promise.resolve(candidates),
    async get(candidate) {
      const found = byName.get(candidate && candidate.name);
      if (!found) return undefined;
      let raw;
      try { raw = readFileSync(found.locator.path, "utf8"); } catch { return undefined; }
      const { meta, content } = parseFrontmatter(raw);
      const definition = {
        name: found.name,
        description: String(meta.description || found.description).trim(),
        invocation: INVOCATION,
        source: found.source,
        provider: found.provider,
        resourceBase: found.resourceBase,
        content,
      };
      if (found.whenToUse) definition.whenToUse = found.whenToUse;
      return definition;
    },
  };
}

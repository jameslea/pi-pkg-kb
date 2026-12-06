import { spawn } from "node:child_process";
import { existsSync, mkdirSync, openSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const KB_DIR = process.env.PI_PKG_KB_DIR ?? join(homedir(), ".pi", "agent", "pkg-kb");
const LOG = join(KB_DIR, "sync.log");

/** 优先环境变量；其次相对扩展文件解析（支持 pi install 到任意目录）；最后退回默认全局目录。 */
function resolveScript(): string {
	if (process.env.PI_PKG_KB_SCRIPT) return process.env.PI_PKG_KB_SCRIPT;
	try {
		const candidate = join(dirname(fileURLToPath(import.meta.url)), "kb.py");
		if (existsSync(candidate)) return candidate;
	} catch {
		// import.meta.url 不可用时走默认路径
	}
	return join(homedir(), ".pi", "agent", "extensions", "pi-pkg-kb", "kb.py");
}

const SCRIPT = resolveScript();

function pythonCandidates(): string[] {
	const list = [process.env.PI_PKG_KB_PYTHON, "python3", "python"].filter(Boolean) as string[];
	return [...new Set(list)];
}

type ExecResult = { stdout: string; stderr: string; code: number };

type KbState = { total: number; verified: number; stale: string[]; embeddings: number };

export default function (pi: ExtensionAPI) {
	let state: KbState | null = null;
	let backgroundStarted = false;

	async function exec(args: string[], opts: { signal?: AbortSignal; timeout?: number } = {}): Promise<ExecResult> {
		const tried: string[] = [];
		for (const py of pythonCandidates()) {
			try {
				const result = await pi.exec(py, [SCRIPT, ...args], opts);
				const missing = result.code === 127 || /not found|No such file|无法执行/i.test(result.stderr || "");
				if (missing) {
					tried.push(py);
					continue;
				}
				return result;
			} catch {
				tried.push(py);
			}
		}
		return {
			stdout: "",
			stderr: `未找到可用的 Python（试过 ${tried.join(", ") || "python3"}）。请安装 Python 3.10+，或用环境变量 PI_PKG_KB_PYTHON 指定解释器路径。`,
			code: 1,
		};
	}

	function startBackgroundSync(kind: "all" | "bootstrap" = "all") {
		if (backgroundStarted) return;
		backgroundStarted = true;
		try {
			mkdirSync(KB_DIR, { recursive: true });
			const out = openSync(LOG, "a");
			const [py] = pythonCandidates();
			const child = spawn(py, [SCRIPT, kind], { detached: true, stdio: ["ignore", out, out] });
			child.unref();
		} catch {
			backgroundStarted = false;
		}
	}

	async function refreshState(): Promise<KbState | null> {
		const result = await exec(["status"], { timeout: 20000 });
		if (result.code !== 0) return null;
		try {
			const s = JSON.parse(result.stdout);
			state = {
				total: s.total ?? 0,
				verified: s.counts?.verified ?? 0,
				stale: s.stale ?? [],
				embeddings: s.embeddings ?? 0,
			};
			return state;
		} catch {
			return null;
		}
	}

	pi.registerTool({
		name: "search_pi_packages",
		label: "Search Pi Packages",
		description:
			"Search the local knowledge base of Pi packages (extensions, skills, themes, prompts) for ones that fit a task. " +
			"Query must be an English description of the capability (package metadata is English); translate Chinese requests first. " +
			"Only verified packages are returned unless include_unverified is true. This tool never installs anything.",
		promptSnippet: "Find Pi packages/extensions that provide a capability the current tools lack",
		promptGuidelines: [
			"Use search_pi_packages when a task needs a capability that no active tool provides, before writing custom code.",
			"Pass search_pi_packages an English capability description, even when the user wrote in Chinese.",
			"Do not install anything with search_pi_packages; show the install command and let the user confirm and run it.",
			"Treat unverified results from search_pi_packages as untrusted and say so explicitly.",
		],
		parameters: Type.Object({
			query: Type.String({ description: "Task or capability to search for, e.g. 'browser automation'" }),
			limit: Type.Optional(Type.Number({ description: "Max results (default 8)" })),
			include_unverified: Type.Optional(
				Type.Boolean({ description: "Also return quarantined packages (young, low downloads, no manifest/repo)" }),
			),
		}),
		async execute(_toolCallId, params, signal) {
			const current = state ?? (await refreshState());
			const prefix: string[] = [];
			if (current && current.total === 0) {
				startBackgroundSync("bootstrap");
				prefix.push("索引为空：已在后台开始首次建库（几分钟），请稍后重试。");
			} else if (current && current.stale.length > 0) {
				startBackgroundSync("all");
				prefix.push(`索引待刷新（${current.stale.join(", ")}），已在后台同步。`);
			}
			const args = ["search", "--query", params.query];
			if (params.limit) args.push("--limit", String(params.limit));
			if (params.include_unverified) args.push("--include-unverified");
			const result = await exec(args, { signal, timeout: 30000 });
			let text = result.code === 0 ? result.stdout : `知识库查询失败：\n${(result.stderr || result.stdout).trim()}`;
			if (prefix.length) text = `${prefix.join("\n")}\n\n${text}`;
			return { content: [{ type: "text", text }], details: { query: params.query } };
		},
	});

	pi.registerCommand("pkg-kb", {
		description: "扩展知识库：status | doctor | sync | quick | pin <name> | unpin <name>",
		handler: async (args, ctx) => {
			const [sub, name] = (args ?? "").trim().split(/\s+/, 2);
			if (!sub || sub === "status") {
				const result = await exec(["status"]);
				if (result.code !== 0) {
					ctx.ui.notify(`知识库状态读取失败：${result.stderr.trim()}`, "error");
					return;
				}
				try {
					const s = JSON.parse(result.stdout);
					const lines = [
						`知识库：${s.total} 个包，verified ${s.counts?.verified ?? 0}，向量 ${s.embeddings ?? 0}`,
						`元数据 ${s.metadata_synced_at ?? "未知"}；下载量 ${s.downloads_synced_at ?? "未知"}；信任信号 ${s.trust_synced_at ?? "未知"}`,
					];
					if (s.empty) lines.push("索引为空：运行 /pkg-kb quick 首次建库（几分钟）");
					else if (s.stale?.length) lines.push(`待刷新：${s.stale.join(", ")}，运行 /pkg-kb sync`);
					else lines.push("数据新鲜，无需操作");
					if (s.sync_running) lines.push("后台同步进行中");
					ctx.ui.notify(lines.join("\n"), s.empty || s.stale?.length ? "warning" : "info");
				} catch {
					ctx.ui.notify(result.stdout.slice(0, 400), "info");
				}
				return;
			}
			if (sub === "doctor") {
				const result = await exec(["doctor"]);
				ctx.ui.notify((result.stdout || result.stderr).trim(), result.code === 0 ? "info" : "warning");
				return;
			}
			if (sub === "sync" || sub === "quick") {
				startBackgroundSync(sub === "quick" ? "bootstrap" : "all");
				ctx.ui.notify(
					`已在后台开始${sub === "quick" ? "快速建库" : "完整同步"}，日志：${LOG}`,
					"info",
				);
				return;
			}
			if ((sub === "pin" || sub === "unpin") && name) {
				const result = await exec([sub, name]);
				ctx.ui.notify(result.stdout.trim() || result.stderr.trim(), result.code === 0 ? "info" : "error");
				return;
			}
			ctx.ui.notify("用法：/pkg-kb status | doctor | sync | quick | pin <name> | unpin <name>", "warning");
		},
	});

	pi.on("session_start", async (event, ctx) => {
		if (event.reason !== "startup" && event.reason !== "reload") return;
		const current = await refreshState();
		if (!current) return; // 环境有问题时静默，交给 /pkg-kb doctor 诊断
		if (current.total === 0) {
			startBackgroundSync("bootstrap");
			if (ctx.hasUI) ctx.ui.notify("扩展知识库为空，已在后台首次建库（几分钟）", "info");
		} else if (current.stale.length > 0) {
			startBackgroundSync("all");
			if (ctx.hasUI) ctx.ui.notify(`扩展知识库待刷新（${current.stale.join(", ")}），已在后台同步`, "info");
		}
	});
}

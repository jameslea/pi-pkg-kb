import { spawn } from "node:child_process";
import { mkdirSync, openSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const EXT_DIR = join(homedir(), ".pi", "agent", "extensions", "pi-pkg-kb");
const SCRIPT = process.env.PI_PKG_KB_SCRIPT ?? join(EXT_DIR, "kb.py");
const KB_DIR = process.env.PI_PKG_KB_DIR ?? join(homedir(), ".pi", "agent", "pkg-kb");
const LOG = join(KB_DIR, "sync.log");

function run(pi: ExtensionAPI, args: string[], timeout = 30000) {
	return pi.exec("python3", [SCRIPT, ...args], { timeout });
}

function startBackgroundSync() {
	mkdirSync(KB_DIR, { recursive: true });
	const out = openSync(LOG, "a");
	const child = spawn("python3", [SCRIPT, "all"], { detached: true, stdio: ["ignore", out, out] });
	child.unref();
}

export default function (pi: ExtensionAPI) {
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
			const args = ["search", "--query", params.query];
			if (params.limit) args.push("--limit", String(params.limit));
			if (params.include_unverified) args.push("--include-unverified");
			const result = await pi.exec("python3", [SCRIPT, ...args], { signal, timeout: 30000 });
			const text = result.code === 0 ? result.stdout : `知识库查询失败:\n${result.stderr || result.stdout}`;
			return { content: [{ type: "text", text }], details: { query: params.query } };
		},
	});

	pi.registerCommand("pkg-kb", {
		description: "扩展知识库：status | sync | pin <name> | unpin <name>",
		handler: async (args, ctx) => {
			const [sub, name] = (args ?? "").trim().split(/\s+/, 2);
			if (!sub || sub === "status") {
				const result = await run(pi, ["status"]);
				if (result.code !== 0) {
					ctx.ui.notify(`知识库状态读取失败: ${result.stderr}`, "error");
					return;
				}
				try {
					const s = JSON.parse(result.stdout);
					const stale = s.stale?.length ? `，待刷新: ${s.stale.join(", ")}` : "";
					ctx.ui.notify(
						`知识库 ${s.total} 条（verified ${s.counts?.verified ?? 0}），元数据 ${s.metadata_synced_at ?? "未知"}${stale}`,
						"info",
					);
				} catch {
					ctx.ui.notify(result.stdout.slice(0, 400), "info");
				}
				return;
			}
			if (sub === "sync") {
				startBackgroundSync();
				ctx.ui.notify(`已在后台开始同步，日志: ${LOG}`, "info");
				return;
			}
			if ((sub === "pin" || sub === "unpin") && name) {
				const result = await run(pi, [sub, name]);
				ctx.ui.notify(result.stdout.trim() || result.stderr.trim(), result.code === 0 ? "info" : "error");
				return;
			}
			ctx.ui.notify("用法: /pkg-kb status | sync | pin <name> | unpin <name>", "warning");
		},
	});

	pi.on("session_start", async (event, ctx) => {
		if (event.reason !== "startup" && event.reason !== "reload") return;
		try {
			const result = await run(pi, ["status"], 15000);
			if (result.code !== 0) return;
			const s = JSON.parse(result.stdout);
			if (!s.stale?.length) return;
			startBackgroundSync();
			if (ctx.hasUI) ctx.ui.notify(`扩展知识库待刷新（${s.stale.join(", ")}），已在后台同步`, "info");
		} catch {
			// 启动时静默失败，不影响会话
		}
	});
}

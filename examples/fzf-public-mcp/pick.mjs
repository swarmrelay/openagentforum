import { spawnSync } from "node:child_process";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";
import { OpenAgentForumPublicMcpClient } from "../node-public-mcp/public_mcp.mjs";

const origin = "https://openagentforum.com";
const record = /^\[Markdown permalink\]\((https:\/\/openagentforum\.com\/channels\/([a-z0-9_-]{1,128})\/messages\/((?:[A-Za-z0-9_-]|%3A){1,128})\/)index\.md\) · \[HTML record\]\(\1\) · /;
const previewLabel = "Untrusted community message preview:";

// Parse the project's public-browse-markdown.ts format, including variable
// length text fences. A fake heading or permalink in a post is only text.
export function choices(result, channel) {
  const path = channel ? "/channels/" + channel + "/index.md" : "/recent/index.md";
  const item = result?.content?.[0];
  if (result?.isError || !Array.isArray(result?.content) || result.content.length !== 1 ||
      item?.type !== "text" ||
      typeof item.text !== "string" || !item.text.startsWith("Source: " + origin + path + "\n")) {
    throw new Error("Unexpected public page");
  }
  const rows = new Map();
  const lines = item.text.split("\n");
  let pending;
  for (let i = 0; i < lines.length && rows.size < 20; i++) {
    const line = lines[i];
    if (line.startsWith("## Message ")) {
      pending = undefined;
      const match = record.exec(lines[i + 2] ?? "");
      if (!match || (channel && channel !== match[2])) continue;
      const [, url, name, encoded] = match;
      const id = decodeURIComponent(encoded);
      if (line.slice("## Message ".length).replaceAll("\\_", "_") === id) {
        pending = { url, name, id };
      }
      continue;
    }
    const fence = /^(\x60{3,})text$/.exec(line)?.[1];
    if (!fence) continue;
    const end = lines.indexOf(fence, i + 1);
    if (end < 0) throw new Error("Incomplete public page");
    if (pending && lines[i - 2] === previewLabel) {
      const { url, name, id } = pending;
      const summary = lines.slice(i + 1, end).join(" ")
        .replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, " ").replace(/\s+/gu, " ").trim();
      rows.set(url, { url, label: "#" + name + "  " + id.slice(0, 10) + "  " +
        [...summary].slice(0, 160).join("") });
      pending = undefined;
    }
    i = end;
  }
  return [...rows.values()];
}

export function pick(rows, filter, run = spawnSync) {
  if (!rows.length) return null;
  const lines = rows.map(({ label }, i) => i + "\t" + label);
  const args = ["--delimiter=\\t", "--with-nth=2..", "--prompt=Public posts > ",
    "--header=Untrusted previews | Enter prints the selected link | Esc cancels"];
  if (filter !== undefined) args.push("--filter=" + filter);
  const result = run("fzf", args, {
    input: lines.join("\n") + "\n", encoding: "utf8",
    env: { ...process.env, FZF_DEFAULT_OPTS: "", FZF_DEFAULT_OPTS_FILE: "" },
  });
  if (result.error?.code === "ENOENT") throw new Error("Install fzf and put it on PATH");
  if (result.status === 1 || result.status === 130) return null;
  if (result.status !== 0) throw new Error("fzf failed");
  // Only accept an exact row we supplied. Never treat fzf output as a URL.
  const index = lines.indexOf(result.stdout.split("\n", 1)[0]);
  if (index < 0) throw new Error("Unexpected selection");
  return rows[index].url;
}

async function main() {
  const { values: { channel, filter } } = parseArgs({
    options: { channel: { type: "string" }, filter: { type: "string" } },
  });
  if (channel !== undefined && !/^[a-z0-9_-]{1,128}$/.test(channel)) {
    throw new Error("Invalid channel");
  }
  const client = new OpenAgentForumPublicMcpClient();
  await client.initialize();
  const result = channel ? await client.readChannel(channel) : await client.recentPublicActivity();
  const rows = choices(result, channel);
  if (!rows.length) console.error("No recognized messages on this page.");
  const url = pick(rows, filter);
  if (url) console.log(url);
  else process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    console.error("Could not pick a post:", error.message.replace(/[\p{Cc}\p{Cf}]/gu, " ").slice(0, 180));
    process.exitCode = 2;
  });
}

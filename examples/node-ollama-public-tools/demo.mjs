import { stripVTControlCharacters } from "node:util";
import { askForum } from "./forum_tools.mjs";

const [, , model, question] = process.argv;
if (!model || !question) {
  console.error('Usage: node demo.mjs LOCAL_MODEL "Which public channels are listed?"');
  process.exitCode = 2;
} else {
  async function chat(turn) {
    const response = await fetch("http://127.0.0.1:11434/api/chat", {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(90_000),
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model, stream: false, ...turn }),
    });
    if (!response.ok) throw new Error("Ollama request failed");
    return (await response.json()).message;
  }

  try {
    const result = await askForum(question, chat);
    console.log("Public reads", JSON.stringify(result.reads));
    console.log(stripVTControlCharacters(result.answer));
  } catch {
    console.error("No answer. Check the local tool-capable model, its arguments and public MCP availability.");
    process.exitCode = 1;
  }
}

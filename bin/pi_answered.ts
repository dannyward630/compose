import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

export default function (pi) {
  pi.on("input", (event) => {
    if (event.source === "interactive" && process.env.COMPOSE_TEAMMATE) {
      try {
        spawnSync("python3", [fileURLToPath(new URL("fc_answered.py", import.meta.url))], { input: JSON.stringify({ hook_event_name: "UserPromptSubmit", prompt: event.text }), timeout: 8000 });
      } catch {}
    }
    return { action: "continue" };
  });
}

// The Ask tab's logic without the DOM: Server-Sent Events parsing, the answer model built from
// the chat service's events (ARCHITECTURE.md section 9.4), tool-step labels, error wording and a
// small markdown renderer that escapes everything first.
import { GEO } from "./config.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const short = (token) => GEO[token]?.short ?? token;

/** Returns feed(chunk) -> [{type, data}]; keeps partial events between chunks. */
export function createParser() {
  let buffer = "";
  return (chunk) => {
    buffer += chunk.replace(/\r\n/g, "\n");
    const events = [];
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let type = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) type = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      try {
        events.push({ type, data: JSON.parse(data) });
      } catch {
        // a malformed event is skipped; the stream goes on
      }
    }
    return events;
  };
}

export const newAnswer = () => ({ blocks: [], actions: [], citations: [], error: null, done: false, usage: null,
  outOfScope: false });

/** Apply one event to the answer model (mutates and returns it). */
export function applyEvent(answer, { type, data }) {
  const last = answer.blocks.at(-1);
  if (type === "text") {
    if (last?.type === "text" && last.step === data.step) last.text += data.delta;
    else answer.blocks.push({ type: "text", step: data.step, text: data.delta });
  } else if (type === "plan") {
    // the text of that step came before tool calls: the model narrating its plan
    for (const b of answer.blocks) if (b.type === "text" && b.step === data.step) b.type = "plan";
  } else if (type === "tool") {
    let steps = last;
    if (steps?.type !== "steps") answer.blocks.push((steps = { type: "steps", items: [] }));
    const preparing = steps.items.find((it) => it.preparing && it.name === data.name && it.step === data.step);
    if (data.status === "preparing") {
      if (!preparing) steps.items.push({ name: data.name, args: {}, step: data.step, status: "running", preparing: true });
    } else if (data.status === "start") {
      if (preparing) Object.assign(preparing, { args: data.args ?? {}, preparing: false });
      else steps.items.push({ name: data.name, args: data.args ?? {}, step: data.step, status: "running" });
    } else {
      const item = [...steps.items].reverse()
        .find((it) => it.name === data.name && it.step === data.step && it.status === "running");
      if (item) Object.assign(item, { status: data.status, ms: data.ms });
    }
  } else if (type === "action") {
    answer.actions.push(data);
  } else if (type === "citation") {
    if (!answer.citations.includes(data.source)) answer.citations.push(data.source);
  } else if (type === "error") {
    answer.error = data;
  } else if (type === "done") {
    answer.done = true;
    answer.usage = data.usage ?? null;
    for (const b of answer.blocks) if (b.type === "steps") b.items = b.items.filter((it) => !it.preparing);
    answer.blocks = answer.blocks.filter((b) => b.type !== "steps" || b.items.length);
    answer.outOfScope = Boolean(data.out_of_scope);
  }
  return answer;
}

/** A one-line description of a tool call, e.g. "Looked up overlaps of ZIP 60614 with County". */
export function describeTool(name, a = {}) {
  const ids = Array.isArray(a.ids) ? a.ids.length : 0;
  switch (name) {
    case "find_geography":
      return `Looked up “${a.query}”${a.geo_type ? ` (${short(a.geo_type)})` : ""}`;
    case "get_overlaps":
      return `Looked up overlaps of ${short(a.geo_type)} ${a.geoid}` +
        (a.targets?.length ? ` with ${a.targets.map(short).join(", ")}` : "");
    case "crosswalk":
      return `Crosswalked ${ids} ${short(a.source)} → ${short(a.target)}`;
    case "apportion":
      return `Moved ${Object.keys(a.values ?? {}).length} values ${short(a.source)} → ${short(a.target)}` +
        ` (${a.method ?? "sum"})`;
    case "list_geographies":
      return "Checked the available geographies";
    case "search_docs":
      return `Searched the docs for “${a.query}”`;
    default:
      return `Used ${name}`;
  }
}

const ERRORS = {
  LLM_UNAVAILABLE: "The local model isn't answering. Start it (scripts/start_all.sh) and try again.",
  TOOLS_UNAVAILABLE: "The crosswalk tools aren't available. Is the API running on port 8000?",
  WARMING_UP: "The model is still loading (about 30 s after start). Try again shortly.",
  BUSY: "Another question is still being answered.",
  STEP_LIMIT: "The assistant needed too many lookups and stopped. Try a more specific question.",
  CHAT_OFFLINE: "The chat service isn't running on port 8001. Start it (scripts/start_all.sh).",
  STOPPED: "Stopped.",
  INTERNAL: "The chat service hit an unexpected error; see its log.",
};

export function errorMessage({ code, detail } = {}) {
  return ERRORS[code] ?? detail ?? "Something went wrong.";
}

/** Escaped text with **bold**, `code`, bullet and numbered lists, and paragraphs. */
export function renderMarkdown(text) {
  const inline = (s) => esc(s)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
  const out = [];
  let list = null;
  for (const raw of String(text ?? "").split("\n")) {
    const line = raw.trimEnd();
    const item = line.match(/^\s*(?:([-*])|(\d+)\.)\s+(.*)$/);
    if (item) {
      const tag = item[1] ? "ul" : "ol";
      if (list !== tag) {
        if (list) out.push(`</${list}>`);
        out.push(`<${tag}>`);
        list = tag;
      }
      out.push(`<li>${inline(item[3])}</li>`);
      continue;
    }
    if (list) {
      out.push(`</${list}>`);
      list = null;
    }
    if (line.trim()) out.push(`<p>${inline(line)}</p>`);
  }
  if (list) out.push(`</${list}>`);
  return out.join("");
}

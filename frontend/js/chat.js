// The Ask tab: send a question with the map context, stream the answer from the chat service
// (agent_service on :8001), show tool steps, planning notes and errors. The map keeps working
// whatever happens here.
import { describeAction } from "./actions.js";
import { CHAT } from "./config.js";
import { applyEvent, createParser, describeTool, errorMessage, newAnswer, renderMarkdown } from "./chatstream.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function stepsHtml({ items }, done) {
  const running = items.find((it) => it.status === "running");
  const failed = items.filter((it) => it.status === "error").length;
  const ms = items.reduce((sum, it) => sum + (it.ms ?? 0), 0);
  const summary = running && !done
    ? `${esc(describeTool(running.name, running.args))}…`
    : `${items.length} lookup${items.length === 1 ? "" : "s"}${failed ? `, ${failed} retried` : ""} · ${ms} ms`;
  return `<details class="steps"><summary>${summary}</summary><ul>${items.map((it) => `
    <li class="${it.status}">${it.status === "error" ? "✗" : it.status === "running" ? "…" : "✓"}
      ${esc(describeTool(it.name, it.args))}${it.ms != null ? ` <small>${it.ms} ms</small>` : ""}</li>`).join("")}
  </ul></details>`;
}

function answerHtml(answer) {
  const blocks = answer.blocks.map((b) => {
    if (b.type === "text") return `<div class="text">${renderMarkdown(b.text)}</div>`;
    if (b.type === "plan") {
      return `<details class="plan"${answer.done || answer.error ? "" : " open"}>
        <summary>Planning</summary>${renderMarkdown(b.text)}</details>`;
    }
    return stepsHtml(b, answer.done || answer.error);
  }).join("");
  const actions = answer.actions.length ? `<ul class="actions" aria-label="Map actions">${answer.actions.map((a, i) =>
    a.status === "skipped"
      ? `<li class="skipped">Skipped: ${esc(describeAction(a))} (${esc(a.reason)})</li>`
      : a.status === "pending"
        ? `<li class="pending"><button type="button" class="apply" data-index="${i}"
            title="Map control is off: click to apply">${esc(describeAction(a, { suggestion: true }))}</button></li>`
        : `<li class="${a.status ?? "running"}">${esc(describeAction(a))}${a.status === "applied" ? "" : "…"}</li>`).join("")}
    </ul>` : "";
  const citations = answer.citations.length
    ? `<p class="sources">Sources: ${answer.citations.map((c) => {
      const parts = c.split(" > ");
      return `<span title="${esc(c)}">${esc(parts.length > 1 ? `${parts[0]} › ${parts.at(-1)}` : c)}</span>`;
    }).join(" · ")}</p>` : "";
  const error = answer.error ? `<p class="error" role="alert">${esc(errorMessage(answer.error))}</p>` : "";
  const typing = answer.done || answer.error ? "" : `<p class="typing" aria-label="Answering">●●●</p>`;
  return blocks + actions + citations + error + typing;
}

/**
 * root: the tab's container. getContext(): the map context sent with each question.
 * onAction(action): runs a map action, resolving to {status: "applied"} or {status: "skipped", reason}.
 * onEvent(event, answer): called for every stream event.
 */
export function initChat(root, { getContext = () => null, onAction = async () => ({ status: "skipped",
  reason: "map control is off" }), onEvent = () => {} } = {}) {
  root.innerHTML = `
    <div class="chat-log"></div>
    <form class="chat-form">
      <p class="chat-status" hidden></p>
      <label class="control"><input type="checkbox" name="control"> Let the assistant control the map</label>
      <textarea name="q" rows="2" maxlength="2000"
        placeholder="Ask about an area, its overlaps, or how this map works…" aria-label="Your question"></textarea>
      <div class="chat-buttons">
        <button type="button" class="reset">New chat</button>
        <button type="submit" class="send">Ask</button>
      </div>
    </form>`;
  const log = root.querySelector(".chat-log");
  const form = root.querySelector(".chat-form");
  const input = form.querySelector("textarea");
  const send = form.querySelector(".send");
  const status = form.querySelector(".chat-status");
  const control = form.querySelector('input[name="control"]');
  let controller = null;
  try {
    control.checked = localStorage.getItem("crosswalk.mapControl") !== "off";
  } catch {
    control.checked = true;                                    // storage blocked: the default, on
  }
  control.addEventListener("change", () => {
    try {
      localStorage.setItem("crosswalk.mapControl", control.checked ? "on" : "off");
    } catch {
      // not remembered, still applies to this page
    }
  });

  /** Run one map action and re-render its answer when it settles. */
  function apply(entry, render) {
    entry.status = "running";
    render();
    Promise.resolve(onAction(entry)).then((result) => {
      Object.assign(entry, result);
      render();
    });
  }

  const setStatus = (text) => {
    status.textContent = text ?? "";
    status.hidden = !text;
  };

  async function checkHealth() {
    try {
      const health = await (await fetch(`${CHAT}/health`)).json();
      setStatus(health.status === "ready" ? null
        : health.status === "warming" ? errorMessage({ code: "WARMING_UP" })
        : !health.tools.ok ? errorMessage({ code: "TOOLS_UNAVAILABLE" })
        : errorMessage({ code: "LLM_UNAVAILABLE" }));
    } catch {
      setStatus(errorMessage({ code: "CHAT_OFFLINE" }));
    }
  }

  function bubble(cls, html) {
    const el = document.createElement("div");
    el.className = `msg ${cls}`;
    el.innerHTML = html;
    log.append(el);
    log.scrollTop = log.scrollHeight;
    return el;
  }

  async function ask(question) {
    question = question.trim();
    if (!question || controller) return;
    bubble("user", `<p>${esc(question)}</p>`);
    const el = bubble("assistant", "");
    const answer = newAnswer();
    let frame = 0;
    const render = () => {
      frame = 0;
      const pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
      el.innerHTML = answerHtml(answer);
      el.classList.toggle("out-of-scope", answer.outOfScope);
      if (pinned) log.scrollTop = log.scrollHeight;
    };
    const schedule = () => { frame ||= requestAnimationFrame(render); };
    el.chat = { answer, schedule };                             // for suggestion buttons

    controller = new AbortController();
    send.textContent = "Stop";
    input.value = "";
    try {
      const res = await fetch(`${CHAT}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: question, map_context: getContext(), map_control: control.checked }),
        signal: controller.signal,
      });
      if (!res.ok) {
        const problem = await res.json().catch(() => ({}));
        answer.error = { code: problem.code ?? `HTTP_${res.status}`, detail: problem.detail };
      } else {
        const feed = createParser();
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          for (const event of feed(value)) {
            applyEvent(answer, event);
            onEvent(event, answer);
            if (event.type === "action") {
              const entry = answer.actions.at(-1);
              if (control.checked) apply(entry, schedule);
              else entry.status = "pending";                   // shown as a button to click
            }
            schedule();
          }
        }
      }
    } catch (err) {
      answer.error = { code: err.name === "AbortError" ? "STOPPED" : "CHAT_OFFLINE" };
    } finally {
      controller = null;
      send.textContent = "Ask";
      if (frame) cancelAnimationFrame(frame);
      frame = 0;                          // map actions may still finish and re-render later
      if (!answer.done && !answer.error) answer.error = { code: "INTERNAL", detail: "The answer stopped early." };
      render();
      if (["CHAT_OFFLINE", "LLM_UNAVAILABLE", "TOOLS_UNAVAILABLE"].includes(answer.error?.code)) checkHealth();
    }
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (controller) controller.abort();
    else ask(input.value);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
  log.addEventListener("click", (e) => {
    const button = e.target.closest("button.apply");
    const host = button?.closest(".msg.assistant");
    if (!host?.chat) return;
    apply(host.chat.answer.actions[Number(button.dataset.index)], host.chat.schedule);
  });
  root.querySelector(".reset").addEventListener("click", async () => {
    if (controller) return;
    try {
      await fetch(`${CHAT}/chat/reset`, { method: "POST" });
    } catch {
      // offline: clearing the screen is still what the user asked for
    }
    log.innerHTML = "";
    input.focus();
  });

  return {
    ask,
    checkHealth,
    prefill(text) {
      input.value = text;
      input.focus();
      input.setSelectionRange(text.length, text.length);
    },
    focus: () => input.focus(),
  };
}

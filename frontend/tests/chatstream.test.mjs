// node --test frontend/tests/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { applyEvent, createParser, describeTool, errorMessage, newAnswer, renderMarkdown } from "../js/chatstream.js";

const sse = (type, data) => `event: ${type}\ndata: ${JSON.stringify(data)}\n\n`;

test("parser handles events split across chunks", () => {
  const feed = createParser();
  const body = sse("text", { delta: "Hi", step: 1 }) + sse("done", { usage: null, steps: 0 });
  const cut = 17;
  const events = [...feed(body.slice(0, cut)), ...feed(body.slice(cut))];
  assert.deepEqual(events, [{ type: "text", data: { delta: "Hi", step: 1 } },
                            { type: "done", data: { usage: null, steps: 0 } }]);
});

test("parser skips malformed events and keeps going", () => {
  const feed = createParser();
  assert.deepEqual(feed("event: text\ndata: {oops\n\n" + sse("done", {})), [{ type: "done", data: {} }]);
});

function play(events) {
  const answer = newAnswer();
  for (const [type, data] of events) applyEvent(answer, { type, data });
  return answer;
}

test("story 1: tool steps then streamed text", () => {
  const answer = play([
    ["tool", { name: "find_geography", args: { query: "60614" }, status: "start", step: 1 }],
    ["tool", { name: "find_geography", args: { query: "60614" }, status: "done", ms: 67, step: 1 }],
    ["tool", { name: "get_overlaps", args: { geo_type: "ZCTA", geoid: "60614" }, status: "start", step: 2 }],
    ["tool", { name: "get_overlaps", args: { geo_type: "ZCTA", geoid: "60614" }, status: "done", ms: 33, step: 2 }],
    ["text", { delta: "Cook ", step: 3 }],
    ["text", { delta: "County.", step: 3 }],
    ["done", { usage: { prompt_tokens: 10 }, steps: 2 }],
  ]);
  assert.equal(answer.blocks.length, 2);
  assert.deepEqual(answer.blocks[0].items.map((i) => [i.name, i.status, i.ms]),
                   [["find_geography", "done", 67], ["get_overlaps", "done", 33]]);
  assert.deepEqual(answer.blocks[1], { type: "text", step: 3, text: "Cook County." });
  assert.ok(answer.done && answer.usage.prompt_tokens === 10);
});

test("plan event turns that step's text into a planning note", () => {
  const answer = play([
    ["text", { delta: "To answer this, I need to…", step: 1 }],
    ["plan", { step: 1 }],
    ["tool", { name: "find_geography", args: {}, status: "start", step: 1 }],
    ["tool", { name: "find_geography", args: {}, status: "error", ms: 5, step: 1 }],
    ["text", { delta: "Done.", step: 2 }],
  ]);
  assert.deepEqual(answer.blocks.map((b) => b.type), ["plan", "steps", "text"]);
  assert.equal(answer.blocks[1].items[0].status, "error");
});

test("errors, actions and citations are collected", () => {
  const answer = play([
    ["action", { tool: "show_overlaps", args: { target: "County" } }],
    ["citation", { source: "README > Weights" }],
    ["citation", { source: "README > Weights" }],
    ["error", { code: "LLM_UNAVAILABLE", detail: "x" }],
    ["done", { error: "LLM_UNAVAILABLE" }],
  ]);
  assert.equal(answer.actions.length, 1);
  assert.deepEqual(answer.citations, ["README > Weights"]);
  assert.equal(answer.error.code, "LLM_UNAVAILABLE");
});

test("tool labels read naturally", () => {
  assert.equal(describeTool("find_geography", { query: "60614", geo_type: "ZCTA" }), "Looked up “60614” (ZIP)");
  assert.equal(describeTool("get_overlaps", { geo_type: "ZCTA", geoid: "60614", targets: ["County"] }),
               "Looked up overlaps of ZIP 60614 with County");
  assert.equal(describeTool("crosswalk", { source: "County", target: "CensusTract", ids: ["17031"] }),
               "Crosswalked 1 County → Tract");
  assert.equal(describeTool("apportion", { source: "ZCTA", target: "County", values: { a: 1, b: 2 } }),
               "Moved 2 values ZIP → County (sum)");
});

test("error messages: known codes get plain wording, unknown ones their detail", () => {
  assert.match(errorMessage({ code: "LLM_UNAVAILABLE" }), /local model/);
  assert.equal(errorMessage({ code: "NEW_CODE", detail: "Something specific." }), "Something specific.");
});

test("markdown escapes HTML before formatting", () => {
  assert.equal(renderMarkdown("<img src=x onerror=alert(1)> **bold**"),
               "<p>&#60;img src=x onerror=alert(1)&#62; <strong>bold</strong></p>");
});

test("markdown lists and paragraphs", () => {
  assert.equal(renderMarkdown("Two options:\n1. **ZCTA 01001**\n2. County\n\nWhich one?"),
               "<p>Two options:</p><ol><li><strong>ZCTA 01001</strong></li><li>County</li></ol><p>Which one?</p>");
  assert.equal(renderMarkdown("- a\n- `b`"), "<ul><li>a</li><li><code>b</code></li></ul>");
});

test("out-of-scope answers are flagged and doc searches labelled", () => {
  const answer = play([["text", { delta: "This question is out of scope.", step: 1 }],
                       ["done", { usage: null, steps: 0, out_of_scope: true }]]);
  assert.equal(answer.outOfScope, true);
  assert.equal(play([["done", { usage: null, steps: 0 }]]).outOfScope, false);
  assert.equal(describeTool("search_docs", { query: "afact" }), "Searched the docs for “afact”");
});

test("a preparing step becomes the real step, or disappears if no call follows", () => {
  const answer = play([
    ["tool", { name: "get_overlaps", args: {}, status: "preparing", step: 1 }],
    ["tool", { name: "get_overlaps", args: { geoid: "60614" }, status: "start", step: 1 }],
    ["tool", { name: "get_overlaps", args: { geoid: "60614" }, status: "done", ms: 9, step: 1 }],
    ["tool", { name: "find_geography", args: {}, status: "preparing", step: 2 }],
    ["text", { delta: "Done.", step: 2 }],
    ["done", { usage: null, steps: 1 }],
  ]);
  assert.deepEqual(answer.blocks[0].items.map((i) => [i.name, i.status, i.args.geoid]), [["get_overlaps", "done", "60614"]]);
  assert.equal(answer.blocks.length, 2);
});

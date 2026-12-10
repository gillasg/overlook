import test from "node:test";
import assert from "node:assert/strict";

import {
  activeRuleCount,
  deleteRuleOptimistic,
  removeRule,
  restoreRule,
  withoutPending,
} from "../../web/js/rules_store.js";

const rule = (id, enabled = true) => ({ id, name: `Rule ${id}`, enabled, type: "crowd_threshold" });

function setup() {
  const state = {
    alerts: { rules: [rule("a"), rule("b"), rule("c", false)], events: [] },
    tripwireCount: 2,
    pendingDeletes: new Set(),
  };
  // Stand-in for the drawer's rule list; render() rewrites this node exactly
  // like renderDrawer() rewrites #rules-list from the store.
  const dom = { innerHTML: "" };
  const render = () => {
    dom.innerHTML = state.alerts.rules
      .map((entry) => `<div class="rule" data-rule="${entry.id}"></div>`)
      .join("");
  };
  render();
  return { state, dom, render };
}

test("delete removes the row from the store and DOM before the API resolves", async () => {
  const { state, dom, render } = setup();
  let release;
  const api = { alertDelete: () => new Promise((resolve) => { release = resolve; }) };

  const inFlight = deleteRuleOptimistic({ state, id: "b", api, render });

  // The synchronous part already reconciled: no websocket wait, no reload.
  assert.ok(!dom.innerHTML.includes('data-rule="b"'), dom.innerHTML);
  assert.deepEqual(state.alerts.rules.map((entry) => entry.id), ["a", "c"]);
  assert.equal(state.tripwireCount, 1);
  assert.ok(state.pendingDeletes.has("b"));

  release();
  assert.equal(await inFlight, true);
  assert.ok(!state.pendingDeletes.has("b"));
  assert.ok(!dom.innerHTML.includes('data-rule="b"'));
});

test("rollback restores the row and counter when the API rejects", async () => {
  const { state, dom, render } = setup();
  const notices = [];
  const api = { alertDelete: async () => { throw new Error("500 boom"); } };

  const deleted = await deleteRuleOptimistic({
    state, id: "a", api, render, notify: (message) => notices.push(message),
  });

  assert.equal(deleted, false);
  assert.deepEqual(state.alerts.rules.map((entry) => entry.id), ["a", "b", "c"]);
  assert.ok(dom.innerHTML.includes('data-rule="a"'), dom.innerHTML);
  assert.equal(state.tripwireCount, 2);
  assert.ok(!state.pendingDeletes.has("a"));
  assert.match(notices[0], /500 boom/);
});

test("deleting an unknown rule is a no-op", async () => {
  const { state, render } = setup();
  let calls = 0;
  const api = { alertDelete: async () => { calls += 1; } };
  assert.equal(await deleteRuleOptimistic({ state, id: "missing", api, render }), false);
  assert.equal(calls, 0);
  assert.equal(state.alerts.rules.length, 3);
});

test("pending deletes stay hidden in websocket snapshots until confirmed", () => {
  const rules = [rule("a"), rule("b")];
  const pending = new Set(["b"]);
  assert.deepEqual(withoutPending(rules, pending).map((entry) => entry.id), ["a"]);
  assert.deepEqual(withoutPending(rules, new Set()).map((entry) => entry.id), ["a", "b"]);
});

test("remove/restore/count helpers keep order and enabled tallies", () => {
  const rules = [rule("a"), rule("b"), rule("c", false)];
  const after = removeRule(rules, "b");
  assert.deepEqual(after.map((entry) => entry.id), ["a", "c"]);
  assert.deepEqual(restoreRule(after, rule("b"), 1).map((entry) => entry.id), ["a", "b", "c"]);
  assert.equal(activeRuleCount(rules), 2);
});

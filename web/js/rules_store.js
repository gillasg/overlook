// Pure, framework-free helpers behind the tripwire delete flow.
//
// The drawer used to wait for the next /api/alerts snapshot before repainting,
// and the repaint was skipped whenever the clicked Delete button still held
// focus. The result was a row that stayed on screen until a manual refresh.
// These helpers remove the rule from the store and repaint first, then call the
// API and roll the row back only if the request actually fails.

export function removeRule(rules, id) {
  return (rules || []).filter((rule) => rule.id !== id);
}

export function restoreRule(rules, rule, index = 0) {
  const next = [...(rules || [])];
  const at = Math.max(0, Math.min(index, next.length));
  next.splice(at, 0, rule);
  return next;
}

export function activeRuleCount(rules) {
  return (rules || []).filter((rule) => rule.enabled).length;
}

export function withoutPending(rules, pending) {
  if (!pending || !pending.size) return rules || [];
  return (rules || []).filter((rule) => !pending.has(rule.id));
}

export async function deleteRuleOptimistic({ state, id, api, render, notify } = {}) {
  const rules = state.alerts?.rules || [];
  const index = rules.findIndex((rule) => rule.id === id);
  if (index < 0) return false;
  const removed = rules[index];
  state.pendingDeletes = state.pendingDeletes || new Set();
  state.pendingDeletes.add(id);
  state.alerts = { ...(state.alerts || {}), rules: removeRule(rules, id) };
  state.tripwireCount = activeRuleCount(state.alerts.rules);
  render?.();
  try {
    await api.alertDelete(id);
    state.pendingDeletes.delete(id);
    return true;
  } catch (err) {
    state.pendingDeletes.delete(id);
    state.alerts = {
      ...(state.alerts || {}),
      rules: restoreRule(state.alerts?.rules || [], removed, index),
    };
    state.tripwireCount = activeRuleCount(state.alerts.rules);
    render?.();
    notify?.(`Could not delete tripwire: ${err?.message || err}`);
    return false;
  }
}

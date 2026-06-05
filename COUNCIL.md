# COUNCIL — Cross-Inject Plugin for Model Comparison

> **Status:** Design spec v2 — ready to build when ready.
> The compare module works as-is for manual deliberation. This plugin makes
> cross-injection semi-automatic. Read the module first, use it a few times,
> then build this.
>
> **v2 changes from council session:** capture-at-sink architecture,
> injection framing, `.compare-text-content` selector fix, active-document
> tip, [VERIFY] items flagged.

---

## What It Does

On round 2+, each model's prompt is automatically composed as:

```
[Framing preamble]
[Other models' responses from the previous round, labelled]
[User's steering message]
```

Each model gets fresh signal from the others without getting its own response
back (already in its context — redundant tokens).

The user writes **one** steering message. The plugin fans it out with the
correct cross-injected payload per slot.

---

## Philosophy

- **User is the coordinator.** No AI synthesizer. No auto-summarizer.
  No round caps. No convergence detection. The user decides when they're done.
- **Goal is convergence**, not ranking. When all models start saying the same
  thing, you're done. Which model got there first is irrelevant.
- Scoreboard and blind mode are irrelevant to this workflow — leave them as-is
  for users who want them, but Council doesn't depend on either.
- Keep the UI addition minimal: one toggle button in the MODE row, one small
  status indicator in the header label after it's active.

---

## Pro Tip — Active Document as Council Context

Odysseus injects any open document into the agent system prompt as live
context. Use this intentionally:

**Open COUNCIL.md (or any spec/arch doc) as an active document before
launching a council session.** Every model automatically receives the document
as grounding — no pasting into the prompt, no re-explaining. They're all
working off the same source of truth. Edits suggested mid-session can be
applied directly in the editor.

This also works for: requirements lists, draft PR descriptions, architecture
diagrams, anything you want deliberated against.

> ⚠️ **Gotcha:** Close unrelated documents before running council. An open
> email draft injects as "ACTIVE EMAIL DRAFT" into every pane's system prompt —
> smaller models will get pulled into the email job instead of your question.

---

## Files to Touch

| File | Change |
|------|--------|
| `static/js/compare/state.js` | Add state fields + reset |
| `static/js/compare/selector.js` | Add "Council" button to MODE row |
| `static/js/compare/stream.js` | Capture raw response text at sink |
| `static/js/compare/index.js` | Build per-pane messages, update header + bubble |

No backend changes needed.

---

## [VERIFY] Items — Confirm Against Source Before Patching

Flagged by Opus during council review. Do not assume — confirm these before
writing the final implementation:

- [ ] `[VERIFY]` Real render-target class in `stream.js` — is it `.body` or
      `.compare-text-content`? (Both appear in codebase; export code uses
      `.compare-text-content, .msg-body, .body` fallback chain)
- [ ] `[VERIFY]` `streamToPane` is the correct sink function name in
      `stream.js` and its exact signature
- [ ] `[VERIFY]` Whether `_slotChar` in `index.js` collides with or can be
      reused from the copy in `selector.js` (defined in both)
- [ ] `[VERIFY]` Line ~307 header label match still valid after any upstream
      changes

---

## 1. `state.js`

### Add fields to the `state` object

```js
// ── Before (line ~31, after _parallel) ──
_parallel: true,

// ── After ──
_parallel: true,
_crossInject: false,         // council mode: each pane gets all other panes'
                             // last responses injected into the next round
_lastPaneResponses: [],      // raw text of last round's responses, indexed by
                             // pane position; populated by streamToPane sink,
                             // not by DOM scraping
```

### Update `reset()` to clear responses

```js
// ── Before (end of reset()) ──
state._fetchModelsCache = null;
state._fetchModelsCacheTime = 0;

// ── After ──
state._fetchModelsCache = null;
state._fetchModelsCacheTime = 0;
state._lastPaneResponses = [];
// Note: _crossInject is NOT reset — it's a user preference that should
// survive across comparisons in the same session, like _blindMode.
```

---

## 2. `selector.js` — Add "Council" button to the MODE row

The MODE row is built inside `showModelSelector()`. It contains the Blind,
Parallel, Shuffle, Save, Reset buttons. Find where `state._blindMode` is
toggled — Council goes right after Parallel.

```js
// Council toggle — add to the MODE button group, after the Parallel button
const councilBtn = document.createElement('button');
councilBtn.type = 'button';
councilBtn.id = 'cmp-council-btn';
councilBtn.title = 'Council mode: inject all other models\' responses into each model\'s next prompt';
councilBtn.style.cssText = _modeBtnCSS;  // same CSS as other mode buttons

// Icon: two arrows crossing (cross-inject metaphor)
councilBtn.innerHTML =
  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
  + 'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
  + '<path d="M8 3L3 8l5 5"/><path d="M3 8h13a5 5 0 0 1 0 10h-1"/>'
  + '<path d="M16 21l5-5-5-5"/><path d="M21 16H8a5 5 0 0 1 0-10h1"/>'
  + '</svg>'
  + '<span style="font-size:11px;margin-left:4px;">Council</span>';

councilBtn.classList.toggle('active', state._crossInject);
councilBtn.addEventListener('click', () => {
  state._crossInject = !state._crossInject;
  councilBtn.classList.toggle('active', state._crossInject);
  _updateCouncilHeaderLabel();  // defined in index.js §3e
});

parallelBtn.parentNode.insertBefore(councilBtn, parallelBtn.nextSibling);
```

---

## 3. `stream.js` — Capture at the sink

**This is the most important architectural correction from v1.**

Do NOT scrape rendered output back out of the DOM (`innerText`, `.body`,
`.compare-text-content`). The DOM is a view — reading state back out of it
is fragile and breaks when markup changes.

Capture the raw model string **as it accumulates inside `streamToPane`**,
before it ever hits the DOM. Persist it to `state._lastPaneResponses[i]`
directly from the stream handler.

The exact implementation depends on `streamToPane`'s internal structure
`[VERIFY]`, but the pattern is:

```js
// Inside streamToPane, wherever the final accumulated text is known
// (typically at stream end, after the last chunk is appended):

// ── ADD at stream completion ──
if (paneIdx !== undefined && paneIdx !== null) {
  state._lastPaneResponses[paneIdx] = accumulatedText.trim();
}
```

Where `accumulatedText` is whatever variable `streamToPane` already uses
to build the response string. This is a 1-line addition at the sink.

### DOM fallback (defensive, for edge cases)

If stream.js's internal structure makes sink capture difficult, the DOM
fallback is acceptable but must use the correct selector chain — the export
code (`_buildComparisonMarkdown`) already uses this pattern:

```js
// Correct fallback — NOT just '.body'
const body = lastAiMsg.querySelector('.compare-text-content')
          || lastAiMsg.querySelector('.msg-body')
          || lastAiMsg.querySelector('.body');
return body ? (body.innerText || body.textContent || '').trim() : '';
```

> Qwen3.7 review caught this: `.body` alone breaks when the pane renders
> into `.compare-text-content`. The export function already handles this
> correctly — copy that pattern.

---

## 4. `index.js` — Core logic

### 4a. Injection framing + message builder

The framing matters. Without it, models converge toward whichever response
sounds most confident — drift that looks like agreement. The frame below
explicitly permits a model to hold its position, which is the correct outcome
when it's right and the others are wrong.

```js
const COUNCIL_FRAME =
  'Below are alternative answers from other models to the same prompt. '
  + 'Treat them as input, not authority. Revise your answer ONLY if they '
  + 'reveal an error or a stronger argument. '
  + 'Holding your original position is a valid outcome.\n\n';

/**
 * Build the message to send to pane `paneIdx` in council mode.
 *
 * Format sent to the model:
 *   [framing preamble]
 *   [Model B responded:]
 *   <response text>
 *
 *   [Model C responded:]
 *   <response text>
 *
 *   [Your steering:]
 *   <user's message>
 *
 * The model's OWN previous response is excluded — already in its session
 * context. Sending it again wastes tokens and adds no signal.
 */
function _buildCouncilMessage(paneIdx, userSteering) {
  if (!state._crossInject || !state._lastPaneResponses.length) {
    return userSteering;
  }

  const injected = state._lastPaneResponses
    .map((resp, i) => {
      if (i === paneIdx || !resp) return null;
      const label = state._blindMode
        ? 'Model ' + _slotChar(i)
        : (state._selectedModels[i]?.name || state._selectedModels[i]?.model || 'Model ' + _slotChar(i));
      return `[${label} responded:]\n${resp}`;
    })
    .filter(Boolean);

  if (!injected.length) return userSteering;

  return COUNCIL_FRAME
    + injected.join('\n\n')
    + '\n\n[Your steering:]\n'
    + userSteering;
}
```

### 4b. Response capture (if NOT using sink capture in stream.js)

Only needed if the stream.js sink approach isn't viable. Always capture
regardless of whether `_crossInject` is on — allows toggling council ON
mid-session without losing the previous round.

```js
// ── ADD immediately after the parallel/sequential streaming block ──
state._lastPaneResponses = state._selectedModels.map((_, i) => {
  const hist = document.getElementById('cmp-history-' + i);
  if (!hist) return '';
  const aiMsgs = hist.querySelectorAll('.msg-ai');
  if (!aiMsgs.length) return '';
  const lastAiMsg = aiMsgs[aiMsgs.length - 1];
  // [VERIFY] correct selector — use the same chain as _buildComparisonMarkdown
  const body = lastAiMsg.querySelector('.compare-text-content')
            || lastAiMsg.querySelector('.msg-body')
            || lastAiMsg.querySelector('.body');
  return body ? (body.innerText || body.textContent || '').trim() : '';
});
```

### 4c. Use per-pane messages in streamToPane calls

```js
// ── BEFORE (parallel path, line ~925) ──
await Promise.all(state._paneSessionIds.map((sid, i) =>
  streamToPane(i, sid, message, aiElements[i], { ... })
));

// ── AFTER ──
await Promise.all(state._paneSessionIds.map((sid, i) => {
  const paneMsg = _buildCouncilMessage(i, message);
  return streamToPane(i, sid, paneMsg, aiElements[i], { ... });
}));

// ── BEFORE (sequential path, line ~940) ──
await streamToPane(i, state._paneSessionIds[i], message, aiElements[i], { ... });

// ── AFTER ──
await streamToPane(i, state._paneSessionIds[i], _buildCouncilMessage(i, message), aiElements[i], { ... });
```

### 4d. User message bubble — show steering only, badge injection

```js
// ── AFTER ──
const userMsg = document.createElement('div');
userMsg.className = 'msg msg-user';
userMsg.innerHTML = '<div class="role">You</div><div class="body"></div>';
const userBody = userMsg.querySelector('.body');
userBody.textContent = message;  // clean steering text only — not the full composed payload
const isFollowUpCouncil = state._crossInject
  && state._lastPaneResponses.length
  && state._lastPaneResponses.some(r => r);
if (isFollowUpCouncil) {
  const otherCount = state._lastPaneResponses
    .filter((r, j) => j !== i && r).length;
  const badge = document.createElement('div');
  badge.style.cssText = 'font-size:10px;opacity:0.45;margin-top:3px;font-style:italic;';
  badge.textContent = '↕ council: ' + otherCount + ' response'
    + (otherCount !== 1 ? 's' : '') + ' cross-injected';
  userBody.appendChild(badge);
}
hist.appendChild(userMsg);
```

### 4e. Header label helper

```js
// ── Helper — add near _setSendBtn ──
function _updateCouncilHeaderLabel() {
  const label = document.querySelector('.compare-header-bar span');
  if (!label) return;
  const _modeLabel = ({ search: ' search providers', agent: ' agents',
    research: ' research models' }[state._compareMode] || ' models');
  label.textContent = 'Comparing' + _modeLabel
    + (state._blindMode ? ' (blind)' : '')
    + (state._crossInject ? ' · council' : '')
    + ' · ' + state._timeout + 's timeout';
}

// ── In _buildCompareUI(), initial header label (~line 307) ──
headerLabel.textContent = 'Comparing' + _modeLabel
  + (state._blindMode ? ' (blind)' : '')
  + (state._crossInject ? ' · council' : '')   // ← add this
  + ' · ' + state._timeout + 's timeout';
```

---

## Behaviour Summary

| Scenario | What happens |
|---|---|
| Round 1 | All panes get identical prompt (same as today) |
| Round 2+, council OFF | All panes get identical steering (same as today) |
| Round 2+, council ON | Each pane gets: [framing] + [other responses] + [steering] |
| Council toggled ON after round 1 | Takes effect from round 2 (capture already happened) |
| Council toggled OFF mid-session | Reverts to identical prompt next round |
| Timed-out / errored pane | Empty response, skipped from injection |
| Only 1 pane | `_buildCouncilMessage` returns raw steering (nothing to inject) |

---

## What to NOT touch

- `compare_routes.py` — no backend changes
- `vote.js`, `scoreboard.js` — untouched, still work for users who want them
- `panes.js` — untouched
- Blind mode — works independently; council respects it (slot labels not model names)

---

## Token Cost Reality Check

For 3 models with ~500-token responses each, round 2 in council mode:
- Each model receives ~1000 extra tokens (the other two responses + framing)
- Total overhead vs. plain mode: ~3000 tokens extra per round

That's the deliberate cost — each model seeing the others' work is the point.
Not a bug, not worth optimizing for MVP.

---

## Future Extensions (not for MVP)

- **Summary injection**: 2-sentence summary per model instead of full response.
  Cuts token cost ~80% at fidelity cost. Only worth it if responses routinely
  exceed 500 tokens and cost becomes painful.
- **Selective injection**: Per-pane checkboxes to include/exclude specific
  models from injection for a given round.
- **Persistent council sessions**: Export full deliberation record with round
  annotations. Current markdown export already handles the basics.

---

## Testing Checklist (before shipping)

- [ ] Round 1: all panes receive identical prompt (no injection)
- [ ] Round 2 council ON: pane A does NOT receive its own round-1 response
- [ ] Round 2 council ON: pane A DOES receive B and C round-1 responses
- [ ] Round 2 council ON: framing preamble present in injected payload
- [ ] Round 2 council OFF: all panes receive identical steering
- [ ] Toggle council ON after round 1: takes effect on round 2
- [ ] Toggle council OFF after round 2: round 3 is plain again
- [ ] 2-model session: each pane gets exactly 1 other response
- [ ] 1-model session: no injection, no errors
- [ ] Timed-out pane: empty response gracefully skipped
- [ ] Sequential mode + council: injection works correctly per-pane
- [ ] User bubble shows steering text only, not the composed payload
- [ ] Council badge appears on user bubble when injection happened
- [ ] Header label shows "· council" when active
- [ ] Blind mode + council: injected responses labelled "Model A" not model name
- [ ] Open email draft closed before session (active doc gotcha)

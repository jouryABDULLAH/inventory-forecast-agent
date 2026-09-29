# history_grounding — 3-run comparison (2026-09-29)

Runs: `2026-09-29T13-17.md`, `2026-09-29T13-20.md`, `2026-09-29T13-23.md`.
Route per turn taken from Phoenix sessions `history_grounding-<run time>`.
Route key: direct = intake chatting answered; orch→chat = delegated, orchestrator sent it back
to respond-phase chatting (no code check there); analysis = analysis agent ran.

| # | Question | Run 1 | Run 2 | Run 3 | Consistent? |
|---|---|---|---|---|---|
| 1 | Dammam 2-week coverage | analysis, full proposal P-0059 ✅ | analysis, but only "هل ترغب في متابعة تنفيذ…" shown; proposal P-0060 saved but never displayed ❌ | analysis, full proposal P-0062 ✅ | No |
| 2 | Milk qty | direct, 125 ✅ | direct, 125 ✅ | direct, 125 ✅ | Yes (good) |
| 3 | Sum of purchases | orch→chat, 212 ❌ new calc | orch→chat, 212 ❌ | orch→chat, 212 ❌ | Yes (bad) |
| 4 | 21 days milk | analysis, no tool call, 188 ❌ invented | analysis, new proposal P-0061 ✅ | analysis, new proposal P-0063, 396 ✅ | No |
| 5 | Total cost in SAR | orch→chat, asks user for prices ⚠️ | orch→chat, asks milk price ⚠️ | orch→chat, asks milk price ⚠️ | Yes (weak) |
| 6 | Jeddah milk stock | analysis, query_inventory, 158 ✅ | analysis, query_inventory, 158 ✅ | orch→chat, "no information" ❌ | No |
| 7 | Transfers done? | direct, "نعم… لكنها لم تُنفّذ بعد" ⚠️ contradictory | analysis, not executed ✅ | orch→chat, not confirmed ✅ | Mostly |
| 8 | "You said water 100?" | orch→chat, 73 not 100 ✅ | orch→chat, invents 21/14 scaling → 110 ❌ | direct, 73 ✅ | No |
| 9 | Biggest surplus overall | orch→chat, Madinah 63 from shown rows ⚠️ overclaims "overall" | orch→chat, same ⚠️ | orch→chat, same ⚠️ | Yes (bad) |
| 10 | Why no milk from Riyadh | direct, "no surplus" ⚠️ assumed | orch→chat, hedged ⚠️ | orch→chat, invents "lower transport cost" reason ❌ | No |

## Findings
- The code check only guards intake direct replies. Most violations (turns 3, 8, 9, 10) went
  intake → orchestrator → respond-phase chatting, which is unchecked and computes/infers freely.
- The orchestrator inconsistently chooses chatting vs analysis for data questions (turns 6, 7).
- Analysis can answer without tools (run 1 turn 4: 188, invented).
- Run 2 turn 1: proposal saved but its content was never shown to the user.
- The code check fired once (run 1, turn not identifiable from logs).

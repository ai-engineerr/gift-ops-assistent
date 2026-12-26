# Time log

All on 26 December 2026, IST. The build was done in one Claude Code session; times come from its timestamps.

| Time | Length | Work |
| --- | --- | --- |
| 14:58 to 15:01 | 3 min | Read the brief and the data; found the planted incidents and the decoys; shortlisted models by true parameter count |
| 15:01 to 15:08 | 7 min | Tools, SQLite store, agent loop, grounding check, API, first tests |
| 15:08 to 15:36 | 28 min | Ran real questions, fixed what broke, repeated (see below) |
| 15:36 to 16:25 | 49 min | Compared 4 models; built the containers and started them from nothing |
| 16:25 to 16:51 | 26 min | Switched to Granite 4.1 3B, fixed what its answers showed, final container runs, transcript, README |
| 17:33 to 17:51 | 18 min | Demo video. Recording it exposed one more bug, the "SOP-defined" one below; fixed it and reran the transcript |
| 17:55 to 18:04 | 9 min | Found and fixed a hole in work-order consent, reran all questions, drew the architecture diagram |
| 18:06 to 18:14 | 8 min | Updated the demo video: screen recording, architecture, tools and memory, the consent bug, final results |

**Total: 2 h 28 min** of session time. Work done outside the session is not included.

Much of the middle was waiting for model downloads and CPU inference.

## What real runs changed

Each of these came from a wrong or rejected answer, not from planning, except the last, which came from reviewing the code.

| Seen | Fixed by |
| --- | --- |
| "The team was alerted", "the duty chiller tripped": neither happened | Tools no longer return SOP actions as if they were events; prompt rule |
| Chilled water at 11.2 °C called "too cold" | `check_sop` states what the problem is |
| Asked for 7 pm, answered with the 07:00 value | Hourly results carry both clock styles |
| "Saturday" looked up as the wrong date | A calendar in the system prompt |
| "The SOP does not specify a threshold for PM2.5" | `query_readings` includes the SOP status |
| "The team will be notified and the standby chiller will be activated" | Rejected in code: this system does neither |
| "Saturday, December 10" (a Thursday) | Weekdays are checked against dates |
| Two work orders requested, step limit reached after one | Limit raised from 6 to 8 |
| Invented averages (12.4, then 14.7) without calling a tool | Already blocked by the check; the correction now says to call a tool |
| A correct answer rejected for naming real building IDs | IDs from the system prompt count as known |
| "It was not 15" rejected, then "the SOP limit of 15" let through | Operator numbers may be denied, but not in a sentence about limits |
| "SOP-defined limit" rejected as if it were an invented SOP ID | An ID must contain a digit |
| "Please tell me..." after an offer counted as consent, so an unrequested work order was possible (found by code review) | Consent needs an instruction or a plain yes, not a mention |

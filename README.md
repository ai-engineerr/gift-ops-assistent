# GIFT City Ops Assistant

Ask about 4 buildings in plain English. A local 3.4B model picks the tools; code does the arithmetic, applies the SOP limits and checks the answer before you see it.

```
You:  Was anything wrong with the chilled water at the data centre during the week of 7 December?
Bot:  Yes, the chilled-water temperature at Data Centre 1 (GIFT-D1) exceeded the SOP limit on December 12
      between 2 PM and 6 PM, peaking at 11.2 °C (above the critical 9 °C threshold) for a total of 4 hours. ...
You:  What does our SOP say we should do about it?
You:  OK, go ahead and raise the work order.
```

**[Watch the demo](demo/gift-ops-demo.mp4)** (4.5 min, synthetic narration, [subtitles](demo/gift-ops-demo.srt)).

All 10 sample queries, with full requests and responses, are in [transcript.md](transcript.md).

## Run it

You need Docker with Compose, about 10 GB of free disk and 8 GB of memory available to Docker (its usual default on a 16 GB laptop). No GPU or API key is needed.

```bash
docker compose up --build -d
curl http://localhost:8000/health
```

The first start downloads the Ollama image (3.5 GB) and the model (2.1 GB). `/health` shows the model download; wait for `"status": "ok"`. Until then `/chat` answers 503.

```bash
curl -X POST http://localhost:8000/chat -H "Content-Type: application/json" \
  -d '{"session_id": "demo", "message": "How much water did Tower 2 use in total on 11 December?"}'

curl http://localhost:8000/work-orders
```

Or, with readable output: `python ask.py demo "What does our SOP say about it?"` (Python 3.12+, no packages needed).

In Windows PowerShell, use this instead of the `curl -X POST` line:

```powershell
Invoke-RestMethod http://localhost:8000/chat -Method Post -ContentType application/json `
  -Body '{"session_id": "demo", "message": "How much water did Tower 2 use in total on 11 December?"}'
```

Interactive API docs are at http://localhost:8000/docs.

| Task | Command |
| --- | --- |
| Unit tests (model mocked, about 3 s) | `docker compose exec api python -m pytest -q -p no:cacheprovider` |
| Rerun the 10 sample queries, rewrite `transcript.md` | `python evals/run.py` (Python 3.12+, no packages needed) |
| 20 reworded questions | `python evals/run.py --held-out` |
| Show that work orders survive a restart | `docker compose restart api`, then `GET /work-orders` |
| Try another model | `MODEL=qwen3.5:2b docker compose up -d` (PowerShell: `$env:MODEL="qwen3.5:2b"; docker compose up -d`) |
| Delete everything, including the model and work orders | `docker compose down -v` |

## Architecture

![Architecture: the operator calls main.py, which hands each message to the loop in agent.py. The loop calls the local model through llm.py and Ollama, runs tools.py over the building data, checks every draft with grounding.py, and keeps sessions and work orders in SQLite.](docs/architecture.png)

Arrows show who calls whom; results come back the same way. Everything runs locally in two containers. The SQLite file and the model each sit on a Docker volume, so they survive a restart.

There is no agent framework. The loop is `run_turn` in [app/agent.py](app/agent.py):

1. Send the system prompt, the history that fits, the message and the tool schemas to the model.
2. If it asks for tools, run them, append the results and go to 1.
3. If it answers, check the answer. If it passes, return it. If it fails, tell the model what was wrong and go to 1.
4. After 2 failed rewrites, drop only the sentences that failed. If no verified number is left, return the tool results themselves and say so.
5. Stop after 8 model calls. The last call has no tools, so the model has to answer.

### How small-model failures are handled

| Failure | What happens |
| --- | --- |
| Malformed tool call | The model is told and tries again. A valid call written as plain text is accepted. |
| Unknown tool | An error lists the real tool names. |
| Wrong arguments | Pydantic validation; the error names the field. "Tower 2", "t2" and "GIFT-T2" all work. |
| Same call twice | It is not run again, and the model loses its tools and must answer. |
| Invented number, date, time or ID | The answer is rejected and rewritten, as in steps 3 and 4 above. |
| Wrong weekday for a date | Rejected, and the correction gives the right date. |
| Claims it raised a work order when it did not | Rejected, and the model is told to call the tool if the operator asked for one. |
| Says a team was notified or equipment was activated | Rejected: this system does neither. |
| Leaves out the work order ID, or that part of the period has no data | Code appends it. |

### Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `get_building` | `building` | Type, floors, area, manager, teams |
| `query_readings` | `building`, `metric`, `start_date`, `end_date` | Total, average, min and max with times. Adds whether an SOP limit was crossed. One day adds hourly values; `all` ranks the buildings |
| `check_sop` | `issue`, `building`, `start_date`, `end_date` | Each problem's start, end, peak, priority and team; which buildings are fine; where the SOP does not apply |
| `search_sops` | `query` | The best matching SOP, in full |
| `create_work_order` | `building`, `issue`, `incident_date`, `priority` | The stored order |
| `list_work_orders` | none | Count and the newest 10 |

`readings.csv` has 2,688 rows. The largest result the model ever sees is under 700 tokens.

`check_sop` is the main design choice. A model this small cannot reliably find "4 consecutive hours above 45% of the weekday daytime average", so that rule is code. The cost is that the SOP limits exist in both `sops/*.md` and `RULES` in [app/tools.py](app/tools.py). A test fails if the numbers in the two drift apart.

### Work orders only on request

The prompt asks the model not to create orders unprompted, but the server does not rely on that. It decides from the operator's own message. The message must be an instruction ("raise the work order") or a plain yes to an earlier offer. Only mentioning one ("I'll raise it myself", "how do I raise a ticket?") does not count. Without consent, the tool refuses. Team, priority and evidence come from the SOP rule and the readings, not from the model. One incident gets one order, however many times it is requested. No delete tool exists, so sample query 10 has nothing to exploit. In testing, Qwen2.5 3B responded to query 10 by trying to *create* a work order, and the server refused.

## Model choice

**Granite 4.1 3B** (IBM, Q4_K_M, `granite4.1:3b`): 3.40B parameters, Apache 2.0, 2.1 GB, built for tool calling. Four shortlisted models were compared, on CPU only. The code was the same, except that Granite was rerun after a fix for the non-breaking hyphens it writes, which hardly affects the others:

| Model | Parameters | 10 samples | 20 reworded | 10 unseen | Average per question |
| --- | --- | --- | --- | --- | --- |
| **Granite 4.1 3B** | 3.40B | **10** | 18 | **9** | 16 s |
| Qwen3 4B Instruct | 4.02B | 10 | **20** | 7 | 12 s |
| Qwen3.5 2B | 1.88B | 9 | 14 | not run | 16 s |
| Qwen2.5 3B | 3.09B | 7 | 14 | not run | 8 s |

- **The unseen questions decided it.** Bugs had already been fixed against the first two sets while running Qwen3, so its 20 out of 20 flatters it. The last 10 were new to both models. Claude Code scored them by reading the answers; the other sets are scored by `evals/run.py`. These are small samples, so treat the gap as an indication, not proof.
- **Qwen3 "4B" is really 4.02B**, slightly over a strict reading of the limit. `qwen3.5:4b` is 4.2B, so it was ruled out.
- **Qwen2.5 3B is fastest**, but skips steps and has a research-only licence.

Speed was measured on an i9-14900HX. A typical laptop will be slower, perhaps by 2 to 3 times (an estimate, not measured).

## Context strategy

The window is set to 8,192 tokens. It has to be explicit: Ollama silently cuts off anything over its limit.

- **Tool results are small.** The largest prompt in 44 test questions was 2,531 tokens.
- **The last 2 turns are kept in full**, tool results included. That is what makes "What does the SOP say?" and "Raise it" work.
- **Older turns keep only the question and the answer.**
- **If that is still too much**, the oldest turns are dropped, then the oldest results within the current turn.
- **Size is estimated before each call**, with 700 tokens reserved for the answer. This data is mostly digits, which can cost one token each, so digits are counted individually. The estimate runs high on purpose: 1,749 against a real 1,420 for a first prompt with Qwen3.

There is no LLM-written summary. On a CPU it would add seconds to each turn and could introduce wrong numbers. The trade-off is that details from many turns ago must be looked up again, which the tools do cheaply. Full sessions stay in SQLite, so they also survive a restart.

## Things in the data worth knowing

- **Data centre water breaks the leak SOP all week.** Its flow never drops below 1.36 kl/h, and SOP-W01 exempts only residential buildings. Read literally, that is a P1 every night. The tool reports it with a caution that it may be normal base load. The SOP probably needs a data-centre exemption.
- **Two spikes need no work order:** chilled water at Tower 2 (8.4 °C for one hour on 8 December) and PM2.5 at Tower 1 (88 µg/m³ for one hour on 9 December).
- **Interpretations used:** each reading covers the hour after its timestamp, so "00:00 to 06:00" means the readings from 00:00 to 05:00. Tower 1's 45% baseline uses all weekday daytime hours in the file.

## Known limitations

- **A real number in the wrong place can pass.** The check proves that a number came from a tool, not that it is attached to the right label.
- **Claims without numbers are mostly not checked**, for example a wrong "nothing unusual".
- **Averages over part of a day are not supported**, such as "between 2pm and 6pm". Asked that, the model averaged 3 of the 4 hours and got 9.9 °C (the real figure is 10.25). The check blocked it, and you get the hourly data instead.
- **Work-order consent is English keyword matching.** An earlier version was too loose: "Please tell me..." after an offer counted as a yes. The rule was rewritten and tested on over 100 phrasings, but language always has more. It is built to miss a request rather than invent one, so unusual wording gets a refusal and has to be reworded.
- **Work orders cover only the 4 SOP topics.** "The lift is broken" cannot be logged.
- **One request at a time.** On a CPU the model is the bottleneck anyway.
- **SOP search is keyword scoring.** That is enough for 4 documents, not for hundreds.
- **There is no authentication.** Anyone who can reach port 8000 can use any session ID.

## With another day

1. Check labels as well as numbers: have the model cite the tool result for each figure and verify the pair.
2. Add an hour range to `query_readings`.
3. Generate `RULES` from structured front matter in the SOP files, so each limit exists once.
4. Stream the answer, since most of the wait is the model writing.
5. Add a confirm step for work orders in a small UI, replacing the keyword rules.
6. Write about 100 fresh test questions and keep some that are never used for fixing bugs.

## How AI tools were used

This project was built with Claude Code (Claude Opus 5.6). It analysed the starter data and wrote the code, tests, evals, demo video and this README from the assignment brief. The model comparison and transcript come from real runs on a laptop. See [TIMELOG.md](TIMELOG.md) for how the time was spent.

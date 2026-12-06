# Testing Happy Bot with installed local models

Use this suite to find out whether a person can get a task done through Happy Bot. It runs on demand from the checkout. The regular Python and QML tests still work without a model.

```sh
scripts/test_assistant.py inventory
scripts/test_assistant.py measure
scripts/test_assistant.py quick
scripts/test_assistant.py full
```

Since 2026-12-06 the full matrix is not the acceptance gate (see [ROADMAP.md](ROADMAP.md), "How acceptance is judged"). The gate is a small set of real requests on the real tools in the throwaway desktop. The simulated desktop is used to measure: `measure` asks each of its requests several times and ranks requests and tools by how often they work. `quick`, `full` and `continue-matrix` remain for a single pass over every wording.

The inventory compares the task catalog to the built-in registry with optional accounts enabled, plus chat-only tools and representative connected tools. Use `inventory --json` to see every task ID, prompt, and mapped operation. A new shipped operation without a mapped task fails the inventory check. A catalog mapping means a task exists. The run reports separately what was offered, which tools ran successfully, and whether the resulting answer or state was correct.

To verify delegation to a configured online helper, run one synthetic handoff explicitly.
For example, use `scripts/test_assistant.py handoff --router LOCAL_ALIAS --helper ONLINE_ALIAS --variant clear`.
The isolated test assigns the named local model the router role for this request. The helper reads a
generated manifest and reports its consignment number. An online helper uses its configured API key
and can incur provider charges. The command prints the path to its receipt. Normal quick and full
runs continue to use local inference. To include that helper for the routed `ask-helper` case only,
pass `--handoff LOCAL_ALIAS ONLINE_ALIAS` when starting the run. The manifest records the selection.
You can also pass this option to `continue-matrix` for a segment retesting a previously blocked handoff.

## Taking over a full run

1. Get the original run ID from the launch output. If returning to this machine, look under `$XDG_RUNTIME_DIR/happy-bot/acceptance/` for the original manifest and its matching `continuation-RUN/` directory. Use the original ID for every segment.
2. Run `scripts/test_assistant.py continue-matrix RUN --status`. If the runner is active, use this read-only command to follow it. If idle, inspect the failed row and the most recent segment manifest, including any `deferred_input_rows`, before restarting.
3. Follow [Fix a failure and continue the matrix](#fix-a-failure-and-continue-the-matrix). Defer a row only when it requires a human decision. Keep the local model responsible for interpreting typos and requests. In a run authorized for a synthetic Claude handoff, limit Claude to the routed handoff case.
4. At handover, give the run ID, worker state, passed and remaining counts across builds, unresolved or deferred rows, and the last repair verified by a live retest. Include elapsed and first-visible-text times with the model and wording measured. Identify any pinned-model, app-suite, guest or physical-device coverage still outstanding.

## Choosing a run

| Command | What it tests |
|---|---|
| `measure` | How often each simulated-desktop request works: the clear wording, three runs, the product's own step allowance. Reports a rate for each request and tool, worst first. Never stops at a failure. |
| `measure --area gui --runs 5` | The same for one area with five runs of each request. `--case`, `--model`, `--steps N` and `--seed N` also apply. |
| `measure --resume RUN` | Continue a measurement after an interruption or a restored model service |
| `quick` | Normal local routing, one clear request from each area and the priority regressions, plus focused app checks |
| `full` | Every clear, mistyped, and conversational scenario with normal routing, then each installed local chat model individually. Includes the full app checks once. A new unfiltered run stops immediately on its first failed or blocked check. |
| `full --quick-first` | Starts with the routed quick selection and full Python and QML suites. The same failure stop applies throughout. If the prefix finishes on this build, the run publishes a quick checkpoint and continues the matrix. |
| `quick --case trip-details --variant typo` | A synthetic trip whose pickup details are buried in the confirmed email attachment |
| `full --area software --model @routed` | Package cases with the configured router and helpers |
| `full --area app` | The Python integration and offscreen Plasma suites, including a search-bar check that expects zero model requests |
| `status RUN` | Results on the original frozen snapshot, including pending, failed, and blocked checks |
| `full --resume RUN` | Resume the saved source snapshot, model configuration, fixture seed, and selection after interruption |
| `continue-matrix RUN` | Retest outstanding issues on the current checkout, then continue the original matrix from its saved position |
| `continue-matrix RUN --status` | Read combined progress across builds, the next check, and its evidence |
| `continue-matrix RUN --status-row N` | Inspect every recorded attempt for original matrix position N, including its source fingerprint and evidence file |
| `rerun-failures RUN` | Start a new run of failures, interruptions, and blocked cases with the original seed. The original results stay available. |

Use `--case`, `--area`, `--variant`, and `--model` repeatedly for multiple selections. A typo in a filter is an error. `--seed N` changes the generated facts in the seeded fixtures. The simulated desktop has a fixed, hand-authored corpus. A full matrix can take many hours on one GPU. Read the elapsed and first-response times from a quick run on the same machine before budgeting a full run.

`--quick-first` requires an unfiltered full run. When the routed quick checks and both full app suites finish on the original snapshot, its run directory contains `quick-report.md` and `quick-summary.json`. The rest of that run uses the same source snapshot and fixture seed. After an interruption, `full --resume RUN` follows the order saved in the manifest. After a repair, use the continuation workflow below.

## Measure how often requests work

A model that samples its replies answers the same request differently each time, so one run of a check says little. `measure` schedules every simulated-desktop request once, then again, up to `--runs` times (default 3), always in the clear wording and on the routed selection unless `--model` names others. Each request may use the product's default number of steps (40) instead of the matrix's 10; `--steps N` changes that.

The report's "Pass rates" section and `summary.json` under `rates` give, worst first, the rate of each request and of each tool the requests are mapped to, and why runs did not work: tool choice, resulting state, an unrequested change, the step limit, no reply, the model service. A run **worked** when the right tool was used and the resulting state is right. Whether the reply also stated the expected fact in the grader's words is counted beside it and does not decide the rate, because the wording graders were the largest source of false failures. The run's outcome is `measured`: runs that did not work are its result, not a failure of the run. A blocked or interrupted check is not a run, and leaves the measurement `incomplete` until it is resumed.

Use the ranking to choose what to improve: a tool whose requests work two times in three has a description, a schema or a result that misleads the model, or a simulated counterpart that is wrong. Read two or three of its failed rows before changing anything, and measure that tool's area again afterwards.

## Fix a failure and continue the matrix

New `quick` runs, including filtered selections, and unfiltered `full` runs stop at their first failed or blocked check. Copy the run ID printed at launch and use it wherever these commands show `RUN`. A continuation preserves each attempt and its build. To verify the entire quick baseline on one build after repairs, start a fresh `quick` run. Use `continue-matrix RUN --max-checks N` when you want to finish a group of retests before releasing the GPU for that baseline. The next continuation picks up the remaining checks.

Every other run continues past failed checks: a filtered `full` run and `rerun-failures`. It stops by itself in one case. When the model service ends three checks in a row with its own error, the service is broken and later results would say nothing about the assistant. Those checks are marked blocked at stage `model service`, the rest stay pending, and `full --resume RUN` retries them once the service is restored. One such error alone stays a failure, because a model can loop by itself. This rule comes from a local engine that, 19 minutes into a run, answered every request that restored its cached prompt with `prediction aborted, token repeat limit reached`, while a short new prompt still worked. Unloading the model, so that the engine dropped its cached state, cured it.

1. Read the cursor and open the failed attempt. Replace `81` with the position shown by status. Both status commands work before the first continuation and while a worker is active.

   ```sh
   scripts/test_assistant.py continue-matrix RUN --status
   scripts/test_assistant.py continue-matrix RUN --status-row 81
   ```

2. Compare the user’s request, the exact arguments the model chose, the tool result it received, its visible answer, and the independently observed outcome. Use the first failing turn in a multi-turn conversation. Choose the repair based on that evidence.

   | Finding | Action |
   |---|---|
   | A tool hid a needed fact, accepted ambiguous arguments, or reported success prematurely | Improve its schema, result, or implementation. Add a focused regression and exercise another wording or fixture. |
   | The simulated environment contradicts itself | Fix the fixture and test the action and its readback together. For example, opening a simulated terminal must make it appear in the simulated window list. |
   | The grader rejected a correct answer or accepted an incorrect one | Regrade the saved answer and test both a correct and an incorrect example. Check every affected turn. A grader fix can leave a genuine model error in the same conversation. |
   | The model had sufficient evidence and still chose incorrectly | Keep the failed attempt. Record what the model saw and where its conclusion diverged. A similar wording that happens to pass does not resolve the failure. |
   | The answer is sensible and the check wants something stricter or different | Do not change the product to satisfy it. Defer the check and ask the maintainer what the expected behaviour should be, showing the saved answer. Examples from the first full run: an offer to install after a lookup, a question in chat when the request said "ask me first", a superseded time that the reply labelled as superseded. |

   Before choosing a row, read the saved answer as the user would. A grader is a set of text rules, and a rule can be stricter than the behaviour anyone asked for. Treating every red check as a defect to engineer away is how request-specific shortcuts got into the chat path.

   The model owns interpretation, tool selection, arguments and the final answer. Keep case-specific phrases, automatic tool calls and answer rewrites out of the product. For product repairs, run the focused checks and then the whole Python suite, which takes about three minutes:

   ```sh
   scripts/test_session.sh env PYTHONPATH=src:tests python3 -m unittest discover -s tests -p 'test_*.py'
   ```

   The matrix only reaches that suite at its very end, so a test left behind by a repair would otherwise stay unnoticed for hours. Install at a checkpoint, when the run pauses for the maintainer or finishes: `scripts/install.sh`, verify the installed files, restart `plasma-plasmashell.service` in the user session, and confirm the panel is active. The matrix tests the frozen snapshot, not the installed build, and an install restarts the chat engine. Fixture, grader and documentation edits require no desktop install.

3. Start the continuation after verifying the repair.

   ```sh
   scripts/test_assistant.py continue-matrix RUN
   ```

   The runner snapshots this checkout. It retests outstanding failures and blocked cases first, in their original order. The case ID, wording variant (`clear`, `typo` or `conversation`), model selection and derived fixture seed come from the original schedule. The actual prompt, fixture and grading code come from the build used for each attempt. For example, a repaired cancellation scenario can quote the exact requested file contents while keeping its original matrix position and variant.

   Once those checks pass, the worker runs the pending positions on that snapshot. An interrupted check can resume on the same source. Each new failure or blocker stops the worker. If the checkout changes during a check, that check finishes on its snapshot and the worker stops before starting another. Repeat these steps with the **same original run ID** to use the next build.

4. Use `--status` to read the number passed **across recorded builds**, the unsupported count, and what remains. `--status-row N` gives the full chronology for one check, from its original result through its latest retest. Each attempt lists the revision, source digest and exact evidence file. A repaired pass and the original failure are both inspectable.

### Continue while a check awaits human input

After the worker stops, pass the original position of each check that needs a person’s decision. For example, if check 6 awaits a decision about a model error:

```sh
scripts/test_assistant.py continue-matrix RUN --status-row 6
scripts/test_assistant.py continue-matrix RUN --defer-input-row 6
```

Deferral applies to **one segment**. Repeat the flag for each outstanding decision on every subsequent launch while it is pending. The segment manifest lists these positions in `deferred_input_rows`. Their attempts and effective statuses are preserved, so a failed check still appears as failed and counts toward remaining work. Other failures still stop the runner for diagnosis.

Once the decision is resolved, omit that position from the deferral flags to return it to the normal queue. The usual repair and same-build retry rules apply. Approval dialogs exercised by the disposable fixtures are part of automated testing and can run unattended.

### Leave a model selection for later

`--defer-model NAME` leaves every check scheduled for that model selection outstanding for one segment. Use the name shown in the status output, such as an installed model's alias. With a single configured chat model, the pinned selection repeats the routed one: the same model answers the same prompts with the same fixture seeds. Deferring it lets the run go on to the app suites:

```sh
scripts/test_assistant.py continue-matrix RUN --defer-model qwen4-35b-a3b-q4_K_M
```

The segment manifest lists the names in `deferred_models`. Omit the flag to return those checks to the queue, for example to use them as a second sample when measuring how often an answer varies.

### Let an unattended run collect failures

`--keep-going N` lets one segment continue past up to N failed checks instead of stopping at the first. Each one stays failed in the ledger, and the segment ends by listing their positions. Use it when nobody is watching and the failures so far have been the model's own, so they can be reviewed together. Keep N small: a fixture or grader defect usually fails every wording of a scenario, and those attempts are wasted. A blocked check still stops the segment at once. After the review, fix what was a tool, fixture or grader defect, defer what needs a decision, and continue as usual.

### Finish on one build

`--status` counts passes **across recorded builds**. After a run with repairs, that number says each check passed on some build, and the last repair could have changed an answer that passed before it. Before calling the matrix green, start a fresh run of the same selection on the final checkout, for example `scripts/test_assistant.py full --model @routed`, and report its first attempts separately from the repaired ones.

A **blocked** check still needs verification. If you fix its environment without changing the source, record why the same build should be retried, for example `scripts/test_assistant.py continue-matrix RUN --retry-same-build "Restored the disposable package guest"`. The reason applies to the next failed or blocked check only. A genuinely **unsupported** model and task combination settles an untouched position and is counted separately from passes. If a previously failed, blocked, or explicitly rechecked task becomes unsupported on retest, it stays blocked pending a usable verification.

If you find a problem in a passing answer, let the current worker stop before starting a continuation with `scripts/test_assistant.py continue-matrix RUN --recheck-row N --reason "What this passing receipt missed"`. Use the original position even if the pass came from a later segment. Repeat `--recheck-row` for additional positions sharing the reason. Each new review stores its time, reason, segment and receipt hash before checking the build or starting any test. Positions flagged at the first continuation run with the other historical failures in original order. A review registered after a segment moves the check ahead of that earlier work until it passes. The worker then resumes outstanding checks, including any interrupted position.

The next launch can omit the review flags. Repeating the same position and reason is safe, even after a new passing attempt. To flag a problem in that later pass, supply a new reason describing its evidence. `--status-row N` shows each review beside the passing receipt it concerns. If the source is unchanged, a reviewed pass has the same environmental retry rule as a failed check.

The continuation ledger lives beside the original run in `$XDG_RUNTIME_DIR/happy-bot/acceptance/continuation-RUN/`. Its manifest and per-segment snapshots and rows survive worker restarts. The original run keeps its own manifest, report, and evidence. As with other acceptance artifacts, the OS may clear the runtime directory at logout or reboot.

A standalone `rerun-failures` run has its own ID and report. Use `continue-matrix` when a passing retest should advance this matrix’s cursor.

## Where actions happen

- **Disposable Plasma guest.** Package install and removal run through the normal approval and terminal path. The grader reads the guest package database and checks the application independently. Native desktop cases read state back from KWin and the clipboard. Each task starts from its own disk overlay. Prepare this environment once before the first full run. [Guest setup](ASSISTANT-GUEST.md)
- **Isolated real tools.** A separate Happy Bot daemon uses real local models over an inference-only relay. Real project files, Git repositories, PDF attachments, calendars, and source pages contain synthetic data. The namespace has its own home, private storage, and network. Cases verify specific facts, files, approvals, and preserved neighboring records.
- **Simulated desktop and accounts.** Hundreds of cases use the production model-facing schemas with a fictional KDE session, devices, and connected services. Calls must supply valid arguments. Read cases check the answer against retrieved evidence. Changes must produce the requested state and preserve unrelated values. Guest results cover real desktop and package actions. Physical devices and private third-party accounts remain separate coverage gaps.
  - *It answers as the real tools do.* Many tools run their production code over fixture backends (`tests/live_assistant/profiles_backends.py`), so the model reads the real wording, receipts and refusals. Where the desktop is only modelled, it must still refuse what the real tool refuses, in the same words. A fixture that is kinder than the product hides failures: the local model once filled a web form with a tool the real browser ignores, and the fixture let it.
  - *Two calls the real tool treats as one are graded as one.* An optional argument sent with its default, a setting repeated with the value it already has, a path written another way, and an action that ends in the same service call leave the same state (`tests/live_assistant/profiles_arguments.py` and `tests/test_live_catalog_equivalence.py`). Each such rule is checked against the production handler and has one call that must pass and one that must still fail.
  - *Text is compared as its reader would.* A message dictated at the end of a request may keep that request's full stop, and a text file may end with a newline. Titles, names, paths and text shared for pasting stay exact. A date may be written in any of the usual English ways.
  - *A harmless guess is allowed before the request.* In the turns of a conversation that only set the scene, a model may look at something (switch to a tab, open a folder) when it replies, or make a new thing that replaces nothing (a file, a note) when its reply names it. A change in the request's own turn, and anything that alters, sends, schedules or removes, is still an unexpected change (`World.harmless_guess`, the maintainer's rule of 2026-12-06).
  - *What it does not exercise.* The simulated tools carry no argument-dependent approval tier, and every approval card is approved, so a call that production would raise to an approval (overwriting a file, Enter in a terminal, a system location) runs at its tool's base tier. Those rules are covered by the unit tests and by the guest and real-tool profiles. The matrix also gives the model 10 model requests for a turn where the product's default is 40 (`tests/live_assistant/engine_worker.py`), so a model that keeps checking its work can run out of steps here before it would for a user. A turn that runs out ends with the model's own report of what was done, which the row keeps as evidence; the check still fails.
- **Other entry points.** Selected text goes through the rewrite endpoint, images through attachment preview and chat, and spoken requests through the voice endpoint and chat with a synthetic microphone and transcription service. Python and QML checks exercise setup, instant search, buttons, notifications, and background work directly.

## Reading results and adding coverage

The configured model interprets chat requests, selects tools and their arguments, and writes the answer. The matrix grades its visible answer and independently observed outcomes. An application-initiated chat tool call or substituted answer is a failure.

On a failure, inspect what the model actually received. Fix incomplete tool results, ambiguous schemas, execution defects or incorrect grading at their source. Preserve a model error when the available evidence and tools were sufficient. Use a fresh wording to check that a repair generalizes. Earlier runs can contain application-generated calls or corrected drafts and should be reported separately.

Every run prints its directory under `$XDG_RUNTIME_DIR/happy-bot/acceptance/`. Open `report.md` for the summary or use `summary.json`, `manifest.json`, and the per-request files in `rows/` for comparisons. The manifest records the revision, source fingerprint, model configuration signature, fixture seed, and original matrix. The private run directory also holds the source snapshot, so later edits in your working tree cannot change a long run. These private files can disappear at logout. Only the scenario definitions and grader tests belong in Git.

Response timing groups passed and failed checks by the scheduled model selection and wording. `@routed` includes the router and any helpers. Each `/ask` turn starts its clock as the fixture sends the request and measures the first nonblank text shown, which can be a preamble. `evidence.chat_turns` records each follow-up separately, including its first choice card or approval prompt and its terminal event when observed. Text-free interactions, cancellations and missing observations are counted separately. The selected-text endpoint returns one complete rewrite, timed from sending the rewrite request until the response is read. Guest chat timing starts inside the running VM, image chat starts after preview, and voice chat starts after transcription. Whole-check elapsed time includes setup and grading.

The first request after the chat engine starts is slower than the rest: the engine loads the model and reads Happy Bot's instructions and tool list before it can answer. On the maintainer's Framework Desktop with Qwen4 that first reply took 52 to 57 seconds, against a median of 5 seconds once warm. An install restarts the engine, so the first check of a segment that follows one carries this cost. Report the two separately.

`summary.json` stores counts and medians under `response_timing`. The compatibility field `first_response_seconds_median` now contains only first chat text by selection. Reading older rows keeps their recorded case-level timing and identifies legacy samples in the report. Older rewrite rows measure their completed result and can include some fixture preparation. Follow-up timings cannot be reconstructed from an old case-level sample.

To follow a synthetic conversation, open its row and read `evidence.chat_turns` in order. Each turn records the fixture prompt, stop status, and final visible reply after the last tool result. Unfinished turns retain available reply text under `partial_text`. Zero-based `call_indices` and `result_indices` refer to the row’s `evidence.calls` and `evidence.results`, including when a provider reuses a call ID. The fixture captures public chat output and excludes hidden reasoning. Real-service fixtures retain the complete tool result delivered by the daemon, including synthetic attachment fields. Older rows keep their original evidence and may contain only the final turn’s reply.

The report counts shipped tools offered to a model, called, and successfully used in a passing task mapped to that exact tool. The per-tool entries in `summary.json` under `shipped_tool_coverage.by_tool` name the passing cases with successful execution evidence. `scheduled_cases` counts distinct task IDs. `cases_by_status` counts each task once for each observed outcome, so a task that passes with one model and fails with another appears in both counts. `checks_by_status` counts individual model and wording combinations, including pending checks. A passing task that used an alternative tool still appears in the case pass count. Its successful tool coverage belongs only to tools both mapped to the task and observed succeeding. When an older manifest lacks the shipped inventory or case mapping, the coverage breakdown is `null`.

A **failure** means an executed task missed its expected result. **Blocked** means the required environment or service could not run. **Unsupported** identifies an inapplicable model combination, such as a text-only model asked to inspect pixels. A required blocked case or unfinished full run reports **incomplete**. A rerun reports separately so a later success cannot hide the first result.

To add coverage, put a distinct user goal and its three forms in the catalog, seed the necessary data, and specify an independent answer or state check. Include a case that makes the grader reject a plausible wrong result. Keep a previous bug easy to reproduce with a stable case ID. Register new capabilities in the inventory and choose the real or simulated environment that can demonstrate the outcome.

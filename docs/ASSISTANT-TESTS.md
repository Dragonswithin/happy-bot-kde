# Testing Happy Bot with installed local models

Use this suite to find out whether a person can get a task done through Happy Bot. It runs on demand from the checkout. The regular Python and QML tests still work without a model.

```sh
scripts/test_assistant.py inventory
scripts/test_assistant.py quick
scripts/test_assistant.py full
```

The inventory compares the task catalog to the built-in registry with optional accounts enabled, plus chat-only tools and representative connected tools. Use `inventory --json` to see every task ID, prompt, and mapped operation. A new shipped operation without a mapped task fails the inventory check. A catalog mapping means a task exists. The run reports separately what was offered, which tools ran successfully, and whether the resulting answer or state was correct.

## Choosing a run

| Command | What it tests |
|---|---|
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

## Fix a failure and continue the matrix

New `quick` runs, including filtered selections, and unfiltered `full` runs stop at their first failed or blocked check. Copy the run ID printed at launch and use it wherever these commands show `RUN`. A continuation preserves each attempt and its build. To verify the entire quick baseline on one build after repairs, start a fresh `quick` run. Use `continue-matrix RUN --max-checks N` when you want to finish a group of retests before releasing the GPU for that baseline. The next continuation picks up the remaining checks.

1. Read the cursor and open the failed attempt. Replace `81` with the position shown by status. Both status commands work before the first continuation and while a worker is active.

   ```sh
   scripts/test_assistant.py continue-matrix RUN --status
   scripts/test_assistant.py continue-matrix RUN --status-row 81
   ```

2. Fix the problem in the checkout, run its focused tests, then start the continuation.

   ```sh
   scripts/test_assistant.py continue-matrix RUN
   ```

   The runner snapshots this checkout. It retests outstanding failures and blocked cases first, in their original order. The case ID, wording variant (`clear`, `typo` or `conversation`), model selection and derived fixture seed come from the original schedule. The actual prompt, fixture and grading code come from the build used for each attempt. For example, a repaired cancellation scenario can quote the exact requested file contents while keeping its original matrix position and variant.

   Once those checks pass, the worker runs the pending positions on that snapshot. An interrupted check can resume on the same source. Each new failure or blocker stops the worker. If the checkout changes during a check, that check finishes on its snapshot and the worker stops before starting another. Repeat these steps with the **same original run ID** to use the next build.

3. Use `--status` to read the number passed **across recorded builds**, the unsupported count, and what remains. `--status-row N` gives the full chronology for one check, from its original result through its latest retest. Each attempt lists the revision, source digest and exact evidence file. A repaired pass and the original failure are both inspectable.

A **blocked** check still needs verification. If you fix its environment without changing the source, record why the same build should be retried, for example `scripts/test_assistant.py continue-matrix RUN --retry-same-build "Restored the disposable package guest"`. The reason applies to the next failed or blocked check only. A genuinely **unsupported** model and task combination settles an untouched position and is counted separately from passes. If a previously failed, blocked, or explicitly rechecked task becomes unsupported on retest, it stays blocked pending a usable verification.

If you find a problem in a passing answer, let the current worker stop before starting a continuation with `scripts/test_assistant.py continue-matrix RUN --recheck-row N --reason "What this passing receipt missed"`. Use the original position even if the pass came from a later segment. Repeat `--recheck-row` for additional positions sharing the reason. Each new review stores its time, reason, segment and receipt hash before checking the build or starting any test. Positions flagged at the first continuation run with the other historical failures in original order. A review registered after a segment moves the check ahead of that earlier work until it passes. The worker then resumes outstanding checks, including any interrupted position.

The next launch can omit the review flags. Repeating the same position and reason is safe, even after a new passing attempt. To flag a problem in that later pass, supply a new reason describing its evidence. `--status-row N` shows each review beside the passing receipt it concerns. If the source is unchanged, a reviewed pass has the same environmental retry rule as a failed check.

The continuation ledger lives beside the original run in `$XDG_RUNTIME_DIR/happy-bot/acceptance/continuation-RUN/`. Its manifest and per-segment snapshots and rows survive worker restarts. The original run keeps its own manifest, report, and evidence. As with other acceptance artifacts, the OS may clear the runtime directory at logout or reboot.

A standalone `rerun-failures` run has its own ID and report. Use `continue-matrix` when a passing retest should advance this matrix’s cursor.

## Where actions happen

- **Disposable Plasma guest.** Package install and removal run through the normal approval and terminal path. The grader reads the guest package database and checks the application independently. Native desktop cases read state back from KWin and the clipboard. Each task starts from its own disk overlay. Prepare this environment once before the first full run. [Guest setup](ASSISTANT-GUEST.md)
- **Isolated real tools.** A separate Happy Bot daemon uses real local models over an inference-only relay. Real project files, Git repositories, PDF attachments, calendars, and source pages contain synthetic data. The namespace has its own home, private storage, and network. Cases verify specific facts, files, approvals, and preserved neighboring records.
- **Simulated desktop and accounts.** Hundreds of cases use the production model-facing schemas with a fictional KDE session, devices, and connected services. Calls must supply valid arguments. Read cases check the answer against retrieved evidence. Changes must produce the requested state and preserve unrelated values. Guest results cover real desktop and package actions. Physical devices and private third-party accounts remain separate coverage gaps.
- **Other entry points.** Selected text goes through the rewrite endpoint, images through attachment preview and chat, and spoken requests through the voice endpoint and chat with a synthetic microphone and transcription service. Python and QML checks exercise setup, instant search, buttons, notifications, and background work directly.

## Reading results and adding coverage

Each tool call in a new row's evidence records who requested it. `origin: model` means the model selected the operation. `origin: application` means Happy Bot initiated it, for example to read a window the user explicitly named before asking the model for an answer. Both count as executions of the tool.

Mail turns can also record `source_check`. Happy Bot can check which message the model actually found or whether an attachment field supports the date in a reply. With `matched` it kept the model's wording. With `corrected` it displayed details from the identified email or quoted the relevant field. The synthetic mail fixture keeps the original wording in `corrected_drafts` so you can compare the model's answer with what the user saw.

Every run prints its directory under `$XDG_RUNTIME_DIR/happy-bot/acceptance/`. Open `report.md` for the summary or use `summary.json`, `manifest.json`, and the per-request files in `rows/` for comparisons. The manifest records the revision, source fingerprint, model configuration signature, fixture seed, and original matrix. The private run directory also holds the source snapshot, so later edits in your working tree cannot change a long run. These private files can disappear at logout. Only the scenario definitions and grader tests belong in Git.

Response timing groups passed and failed checks by the scheduled model selection and wording. `@routed` includes the router and any helpers. Each `/ask` turn starts its clock as the fixture sends the request and measures the first nonblank text shown, which can be a preamble. `evidence.chat_turns` records each follow-up separately, including its first choice card or approval prompt and its terminal event when observed. Text-free interactions, cancellations and missing observations are counted separately. The selected-text endpoint returns one complete rewrite, timed from sending the rewrite request until the response is read. Guest chat timing starts inside the running VM, image chat starts after preview, and voice chat starts after transcription. Whole-check elapsed time includes setup and grading.

`summary.json` stores counts and medians under `response_timing`. The compatibility field `first_response_seconds_median` now contains only first chat text by selection. Reading older rows keeps their recorded case-level timing and identifies legacy samples in the report. Older rewrite rows measure their completed result and can include some fixture preparation. Follow-up timings cannot be reconstructed from an old case-level sample.

To follow a synthetic conversation, open its row and read `evidence.chat_turns` in order. Each turn records the fixture prompt, stop status, and final visible reply after the last tool result. Unfinished turns retain available reply text under `partial_text`. Zero-based `call_indices` and `result_indices` refer to the row’s `evidence.calls` and `evidence.results`, including when a provider reuses a call ID. The fixture captures public chat output and excludes hidden reasoning. Real-service fixtures retain the complete tool result delivered by the daemon, including synthetic attachment fields. Older rows keep their original evidence and may contain only the final turn’s reply.

The report counts shipped tools offered to a model, called, and successfully used in a passing task mapped to that exact tool. The per-tool entries in `summary.json` under `shipped_tool_coverage.by_tool` name the passing cases with successful execution evidence. `scheduled_cases` counts distinct task IDs. `cases_by_status` counts each task once for each observed outcome, so a task that passes with one model and fails with another appears in both counts. `checks_by_status` counts individual model and wording combinations, including pending checks. A passing task that used an alternative tool still appears in the case pass count. Its successful tool coverage belongs only to tools both mapped to the task and observed succeeding. When an older manifest lacks the shipped inventory or case mapping, the coverage breakdown is `null`.

A **failure** means an executed task missed its expected result. **Blocked** means the required environment or service could not run. **Unsupported** identifies an inapplicable model combination, such as a text-only model asked to inspect pixels. A required blocked case or unfinished full run reports **incomplete**. A rerun reports separately so a later success cannot hide the first result.

To add coverage, put a distinct user goal and its three forms in the catalog, seed the necessary data, and specify an independent answer or state check. Include a case that makes the grader reject a plausible wrong result. Keep a previous bug easy to reproduce with a stable case ID. Register new capabilities in the inventory and choose the real or simulated environment that can demonstrate the outcome.

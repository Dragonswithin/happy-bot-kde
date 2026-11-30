# Phase 14 desktop compatibility

Checked on November 27, 2026 in isolated KDE Plasma 6 Wayland sessions. The tests used synthetic documents, images and speech. The configured providers received test questions. The desktop playback device stayed muted.

## Models

| Configuration | What was checked | Outcome |
| --- | --- | --- |
| Local llama.cpp, vision enabled | Local discovery, chat model selection, PDF question dictated through the local transcription service, project search, Settings compatibility test | Answered from the PDF and found the matching source line. The parallel-tool probe returned no calls. |
| Local FastFlowLM model | Settings compatibility test | Answered and handled tools. Its service advertised image support while its configuration had vision turned off. |
| Hosted OpenAI Responses | Settings compatibility test, model switching, PDF grounding, combined text and image question, sourced web answer, retry after a failed service | Passed. The assistant identified the synthetic image color and text-file contents. |
| Hosted Gemini and Claude, through the configured endpoints | Settings compatibility test for streaming, tools, results, handover and vision | Both passed all probe cases. The full attachment workflow was exercised with OpenAI and the local vision model. |
| OpenRouter, LM Studio, Ollama and other custom endpoints | Available through compatible service addresses | No configured instance of these services was exercised in this pass. Use **Test** under **Your models** in the setup wizard's **Chat** step to check a particular endpoint. |

## Speech and files

| Workflow | Outcome |
| --- | --- |
| Local Whisper-compatible transcription endpoint | The microphone workflow accepted a prerecorded synthetic question through a substitute recorder. The real configured service transcribed it. Both the local and hosted model answered the question from the PDF, and the reply’s Read aloud and Stop controls were exercised in each chat. |
| Hosted Whisper-compatible transcription and LM Studio speech input | The multipart request and optional bearer key were exercised with a test service. A live hosted speech account and an LM Studio speech endpoint still need setup for independent verification. |
| Local whisper.cpp CLI | The adapter, model arguments and temporary WAV handling were exercised with a test double. Live transcription requires an installed whisper-cli and a matching model. |
| Live Whisper over D-Bus | A private session-bus service delivered a synthetic final phrase through the real subscription. End-to-end recognition requires a running speech service that emits the supported signal. |
| Speech Dispatcher | A private Speech Dispatcher instance completed synthesis to a WAV and accepted request-scoped cancellation. The desktop's current system voice uses the dummy module and needs a synthesizer configured. |
| Piper | Downloaded and checked a voice against the upstream catalog. The chat’s Read aloud action and Settings voice preview both generated WAV output. The visible Stop control interrupted the file-only test player. Audible quality was not assessed. |
| Attachments | A real Qt window drop staged a PDF, text file and image together. The file picker staged files, removal worked, and a PDF without extractable text produced a warning. Image compatibility is checked before submission. |
| Service recovery | An unreachable daemon and an unreachable model were exercised separately. The composer retained the draft and attachment selection. Switching to an available model and retrying sent the attachment successfully. |

## Search

| Workflow | Outcome |
| --- | --- |
| Project search | Both local and hosted models searched a chosen project through ripgrep. Clicking a match opened Kate. A test edit in a temporary fixture confirmed the cursor was on the matching line. |
| SearXNG through the configured MCP tool | Both local and hosted models used the search tool and linked to the official Kate site. The clickable search result delivered the source URL, which returned HTTP 200. |
| DuckDuckGo, Google and Tavily integrations | These require a configured compatible web-search tool. They were not individually exercised in this pass. |

The tests used a synthetic microphone input and file-only speech output so they could run silently. Personal microphone hardware, speaker loudness and voice quality remain listening checks.

## Beginner setup verification

| Check on November 27, 2026 | Evidence |
| --- | --- |
| Existing English Wikipedia archive | A disposable profile with a freshly installed reader opened the existing August 2026 English full edition in place. With the reader in an isolated network namespace, search returned eight matches and the Eiffel Tower article opened. The archive's inode, size and modification time matched before and after. Monthly updates stayed off. A second clean profile exercised the QML finder and its file-picker acceptance handler against a real daemon. The original query was preserved and the matching article view received a local page URL. |
| On-demand CPU dictation | In an isolated profile with system installer and CLI discovery disabled, setup fetched the private engine and checked the Tiny model download. The engine transcribed a prerecorded English sentence on the CPU. A second setup reused the model with downloads disabled. With all physical devices excluded, a private PipeWire microphone played a recorded human sentence. Happy Bot captured it with pw-record and the newly installed Tiny engine returned the sentence through the voice input endpoint. A live spoken request on the desktop still needs verification. |
| Finder recovery | QML integration tests exercised a failed web setup, a successful retry with the original query, and a Wikipedia setup that returned to article search. These tests used simulated daemon replies. |
| Fresh web search | On a disposable configuration, the recommended account-free Purili source passed the search setup test and returned links to KDE sites. The DuckDuckGo adapter returned an empty result on this connection and setup declined to mark it ready. A freshly set up local Qwen model called the search tool and cited the official KDE homepage from its results. Opening the link through Happy Bot loaded the page in the disposable session’s default Firefox profile. A narrower query for a Plasma release announcement returned no results. |
| Wikipedia updates | The one-time check found the current Kiwix edition for the existing English archive. A simulated newer edition exercised the separate download and checksum verification. A disposable daemon saved the monthly preference, generated the timer, restarted with no reader configured, and removed the timer on request. A simulated newer release exercised monthly notification without starting a download. Both the original updater and Happy Bot’s schedule are off on the maintainer’s desktop. |
| Fresh CPU chat | A disposable profile downloaded and verified the upstream Linux x86-64 engine and pulled qwen3:1.7b. The engine ran on loopback with cloud features disabled. The model passed Happy Bot’s provider checks and answered “Paris” to a question about France. This check started the engine process directly. |
| Fresh Wikipedia download | A disposable profile selected the Welsh introductions edition, downloaded and verified 411,017,356 bytes and configured its reader. With Local only enabled, the finder found and read the Caerdydd article. |
| Fresh meaning search | A disposable profile installed Model2Vec and Datasette LLM and downloaded the small English embedding model. Searching for “medical care for a sick dog” ranked a veterinary note first among three synthetic documents. The finder reported a semantic hit. A second run with the larger model paused after three documents, resumed offline and indexed all 133. A semantic hit survived a daemon restart. Clearing the collection kept the original documents. |
| Fresh filename search | With no chat model, KDE’s Baloo index found a synthetic file by part of its name. Happy Bot opened it, and Kate recorded the exact document path in the disposable desktop session. |
| Fresh read aloud | With standalone Piper excluded, Happy Bot installed its own engine and downloaded a voice. A private PipeWire speaker monitor measured nonzero audio from a generated reply. Stop interrupted playback. Physical speakers and perceived voice quality still need a listening check. |
| Help screenshot, PDF, Tasks and System Info | In a nested KWin session, the authenticated Help endpoints captured a real Qt window with Spectacle. (Help no longer reads text out of the screenshot; that check was retired with it.) The attachment screen’s endpoint extracted a test sentence from a PDF. The task endpoints created, listed and completed a checklist entry. System Info returned the host’s CPU, memory, OS and uptime. |
| CPU screenshot help | In a disposable profile, Qwen3-VL 2B passed the image, tool-call and tool-result probes. Through normal chat with local-only privacy, it read the telescope error from the captured window. With approval required for every tool, the test approved only adding a checklist item and verified the saved task. The model also claimed it had scheduled a notification. The saved task had no reminder or recurrence. |
| Maintainer’s reset KDE account | The installed daemon offered KDE file search with Baloo disabled, Purili for web search, a local model sized for the Radeon 8060S, Whisper Base, and the larger file embedding model. The shared LocalContext index was disconnected. System Info reported the OS and 32 CPU threads. These checks used the installed daemon’s setup endpoints. |
| Wikipedia on the reset desktop | Selecting the existing archive by path configured the reader, and a search returned the Eiffel Tower. The archive lives under /srv and was outside the folders scanned during discovery. At the maintainer’s request, the reader was disconnected again so the file-picker flow can be tried from scratch. The archive was verified in place and scheduled checks are off. |

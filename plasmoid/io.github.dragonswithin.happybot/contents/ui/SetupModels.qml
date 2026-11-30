/*
    SPDX-License-Identifier: MIT
*/

pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts

import org.kde.kirigami as Kirigami

/** Shows the daemon’s model ranking or the saved manual order, each model’s
 * measurements and settings, and the local, online and manual setup flows.
 * Every model shown says in words what it can do (`canDo`): chat and desktop
 * tools, and whether it can be given pictures as input ("Reads pictures"
 * versus "Text only"); a note says that none of them make pictures or hear
 * audio, since Voice typing and Read aloud handle speech for any model.
 * "Use my own server" (`adding === "server"`) opens OwnServerForm.qml, for a
 * model on another computer the user owns; it is added as their own server.
 * Above "Download and set up", DownloadFolder.qml shows where the engine and
 * model are saved and lets the user change it; a change emits `optionsStale`
 * so the owner reloads what fits in the new place.
 * "Your models" (reorder, automatic ranking, Settings, Test, Remove;
 * `yourModels`; Settings opens the model's own settings under its row:
 * LocalEngine.qml for a model on Happy Bot's engine, then ModelDetails.qml)
 * shows on the wizard's Chat step below its choices; it is the only place
 * models are managed, since Settings has no AI Model page. */
ColumnLayout {
    id: section
    spacing: Kirigami.Units.largeSpacing

    property bool guided: false
    signal configured()
    readonly property bool setupBusy: installingStarter || scanning || usingKey !== "" || !!onlineLoader.item?.adding
    readonly property color accent: Look.assistantAccent(page.settings?.ui?.robot_mascot ?? true,
        page.settings?.ui?.robot_style || "pip", Kirigami.Theme.highlightColor)
    function goBack() {
        if (onlineLoader.item?.goBack()) return true;
        if (manualConnection.checked) { manualConnection.checked = false; return true; }
        if (!adding) return false;
        adding = "";
        testResult = "";
        return true;
    }
    property var options: null
    property bool refreshingCatalog: false
    signal refreshCatalog()
    signal optionsStale()  // the large-downloads folder changed: what fits must be worked out again
    readonly property var preferredChat: smaller.checked && options?.lighter ? options.lighter : options?.chat
    readonly property var fittingModels: options?.fitting_models || []
    property string selectedModel: ""
    // What a model can do, in words: the catalog's `vision` means it can be given a picture (a
    // screenshot or photo) as input. Every model answers in text; speech is Voice typing's and Read
    // aloud's job, so it works with any of them.
    function canDo(entry) {
        return entry?.vision
            ? i18n("Can: chat, use your desktop tools, and read pictures you give it, such as screenshots or photos.")
            : i18n("Can: chat and use your desktop tools. It can't read pictures.");
    }
    readonly property var starterChat: fittingModels.length
        ? (fittingModels.find(item => item.model === selectedModel) || options.chat)
        : screenshots.checked && options?.picture && !preferredChat?.vision
        ? options.picture : preferredChat
    readonly property bool localOnly: page.settings?.agent?.local_only === true
    property var starterJob: ({ state: "idle" })
    readonly property bool installingStarter: starterJob.state === "working"
    onOptionsChanged: {
        if (!options?.fitting_models?.some(item => item.model === selectedModel))
            selectedModel = "";
        if (options?.local_setup) {
            starterJob = options.local_setup;
            if (guided && installingStarter) adding = "download";
        }
    }
    function starterRequest(method, path, body) {
        section.page.client.request(method, path, body, function(data) {
            const finished = section.installingStarter && data.state === "done";
            section.starterJob = data;
            if (finished) { section.page.reload(); section.configured(); }
        }, function(data) {
            if (method !== "GET") section.starterJob = {state:"failed", message:data.error || i18n("Local chat setup failed. Try again.")};
        });
    }
    Timer {
        running: section.installingStarter && section.visible
        interval: 1500
        repeat: true
        onTriggered: section.starterRequest("GET", "/models/starter", null)
    }
    required property var page

    readonly property var models: page.settings ? page.settings.models : ({})
    readonly property var modelNames: Object.keys(models).sort()
    readonly property string activeName: page.settings?.active_model || ""
    // `models` and `activeName` update separately when settings reload, so the
    // name can briefly point at a model that is not in the map yet.
    readonly property var active: (activeName && models[activeName]) || null
    readonly property bool automatic: page.settings?.auto_rank_models !== false
    readonly property var order: automatic && page.rankedModels?.length ? page.rankedModels : (page.settings?.model_order || [])
    property string testedName: ""
    readonly property bool showingFound: adding === "local" && found.length > 0
    property var found: []
    property bool scanning: false
    property bool scanned: false
    property bool testing: false
    property string testResult: ""
    property bool testPassed: false
    property string adding: ""   // "", "local" or "online"
    property string usingKey: ""  // the found model being added, while its test runs

    onAddingChanged: manualConnection.checked = false

    // What each model has cost this month (`GET /spend`), for its settings' monthly limit.
    property var costs: ({})
    function loadCosts() {
        page.client.request("GET", "/spend", null, data => { section.costs = data.models || {}; }, () => {});
    }
    Component.onCompleted: loadCosts()

    function isLocal(address) {
        return /^https?:\/\/(127\.[0-9.]+|localhost|\[::1\])(:|\/|$)/.test(address || "");
    }

    // Discovery treats a service root and its /v1 endpoint as the same service.
    function serviceRoot(address) {
        return (address || "").replace(/\/+$/, "").replace(/\/v1$/, "");
    }

    function hostOf(address) {
        const match = (address || "").match(/^https?:\/\/([^\/:]+)/);
        return match ? match[1] : address;
    }


    /** Moves `name` by `delta` places in the order; the first one is the one that answers. */
    function move(name, delta) {
        section.page.save(function(settings) {
            const order = settings.model_order.slice();
            const from = order.indexOf(name);
            const to = Math.max(0, Math.min(order.length - 1, from + delta));
            order.splice(from, 1);
            order.splice(to, 0, name);
            settings.model_order = order;
            settings.active_model = order[0];
        });
    }

    function remove(name) {
        section.testResult = "";
        section.page.save(function(settings) {
            delete settings.models[name];
            settings.model_order = settings.model_order.filter(other => other !== name);
            settings.active_model = settings.model_order[0] || "";
        });
    }

    function showResult(passed, text) {
        section.testPassed = passed;
        section.testResult = text;
    }

    /** Adds a model through the daemon, which tests and places it; `job` is "main" (first) or "none" (last). */
    function use(body, job, key) {
        section.testedName = "";
        section.usingKey = key || "";
        section.page.client.request("POST", "/models/use", Object.assign({ job: job }, body), function(data) {
            section.usingKey = "";
            section.page.settings = data.settings;
            section.showResult(data.passed !== false, data.message);
            if (data.passed !== false) section.configured();
            section.page.reload();
        }, function(data) {
            section.usingKey = "";
            section.showResult(false, data.error || i18n("That did not work"));
        });
    }

    function test(name) {
        section.testedName = name;
        section.testing = true;
        section.testResult = "";
        // The full compatibility check (src/happy_bot/model_check.py): a few small requests.
        section.page.client.request("POST", "/models/check", { name: name }, function(data) {
            section.testing = false;
            section.showResult(data.passed === true, data.message);
            section.page.reload();
        }, function(data) {
            section.testing = false;
            section.showResult(false, data.error || i18n("The test failed"));
        });
    }

    function scan() {
        section.scanning = true;
        section.page.client.request("POST", "/models/discover", {}, function(data) {
            section.scanning = false;
            section.scanned = true;
            section.found = data.services || [];
            if (section.found.length === 0) suggestions.checked = true;
        }, function(data) {
            section.scanning = false;
            section.page.report(data.error || i18n("Could not look for models"), true);
        });
    }

    // The user's models, to reorder, test and remove: above "Add a model" outside the wizard, and in the
    // wizard's Chat step below what it already shows, on its first screen (`adding` empty).
    Component {
        id: yourModels
        SettingsSection {
            appearance: section.page.settings?.ui
            Layout.fillWidth: true
            embedded: section.guided
            title: i18n("Your models")
            iconName: "view-list-details"
            description: section.automatic
                ? i18n("Happy Bot ranks models by tool capability, tested reply time and price. Images and long documents can change which model answers first.")
                : i18n("Happy Bot tries compatible models in your chosen order.")

            SetupCheckBox {
                objectName: "automaticModelOrder"
                text: i18n("Rank models automatically")
                checked: section.automatic
                onToggled: section.page.save(settings => { settings.auto_rank_models = checked; })
            }

            Repeater {
                model: section.order

                ColumnLayout {
                    id: row

                    required property int index
                    required property string modelData
                    readonly property var entry: section.models[modelData] || null
                    readonly property bool local: entry !== null && section.isLocal(entry.base_url)

                    Layout.fillWidth: true
                    spacing: Kirigami.Units.smallSpacing

                    GridLayout {
                        Layout.fillWidth: true
                        // Test and Remove stay on the right, as in the wizard's narrower card; only a really
                        // narrow window puts them under the model.
                        columns: row.width < Kirigami.Units.gridUnit * 16 ? 1 : 2
                        columnSpacing: Kirigami.Units.largeSpacing
                        rowSpacing: Kirigami.Units.smallSpacing

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Kirigami.Units.smallSpacing

                            QQC2.Label {
                                text: i18n("%1.", row.index + 1)
                                font.weight: Font.Bold
                                Layout.preferredWidth: Kirigami.Units.gridUnit * 1.5
                            }

                            Kirigami.Icon {
                                source: row.local ? "computer" : "network-workgroup"
                                Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                                Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 0

                                QQC2.Label {
                                    Layout.fillWidth: true
                                    text: row.modelData
                                    elide: Text.ElideMiddle
                                    font.weight: row.index === 0 ? Font.Bold : Font.Normal
                                }

                                QQC2.Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    font: Kirigami.Theme.smallFont
                                    opacity: 0.7
                                    text: row.entry === null ? ""
                                        : (row.local ? i18n("On this computer, port %1", (row.entry.base_url.match(/:(\d+)(?:\/|$)/) || ["", "?"])[1])
                                                     : i18n("Online at %1", section.hostOf(row.entry.base_url)))
                                          + (row.entry.vision ? i18n(" · reads pictures") : "")
                                          + (row.entry.hand_over_long ? i18n(" · hands long requests on") : "")
                                }
                                QQC2.Label {
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                    font: Kirigami.Theme.smallFont
                                    opacity: 0.7
                                    readonly property var profile: row.entry?.routing_profile
                                    readonly property real rate: (4 * (row.entry?.input_price || 0) + (row.entry?.output_price || 0)) / 5
                                    text: [
                                        profile?.answer_failed ? i18n("Reply test failed") : profile?.reply_ms ? i18n("%1 s test reply", (profile.reply_ms / 1000).toFixed(2)) : i18n("Speed untested"),
                                        profile?.tools === "verified" ? i18n("Tools verified") : profile?.tools === "limited" ? i18n("Tools limited") : i18n("Tools unverified"),
                                        rate > 0 ? i18n("$%1 / million tokens (blended)", Number(rate.toFixed(4))) :
                                            row.local || row.entry?.free_to_use ? i18n("No token charge") : i18n("Price unknown")
                                    ].join(" · ")
                                }
                            }
                        }

                        RowLayout {
                            objectName: "modelRowActions"
                            Layout.alignment: Qt.AlignRight | Qt.AlignTop
                            spacing: Kirigami.Units.smallSpacing

                            ThemedControls.ToolButton {
                                visible: !section.automatic
                                icon.name: "arrow-up"
                                text: i18n("Ask %1 earlier", row.modelData)
                                display: QQC2.AbstractButton.IconOnly
                                enabled: row.index > 0
                                AssistantToolTip {
                                    text: i18n("Move up")
                                    visible: parent.hovered
                                }
                                onClicked: section.move(row.modelData, -1)
                            }

                            ThemedControls.ToolButton {
                                visible: !section.automatic
                                icon.name: "arrow-down"
                                text: i18n("Ask %1 later", row.modelData)
                                display: QQC2.AbstractButton.IconOnly
                                enabled: row.index < section.order.length - 1
                                AssistantToolTip {
                                    text: i18n("Move down")
                                    visible: parent.hovered
                                }
                                onClicked: section.move(row.modelData, 1)
                            }

                            ThemedControls.ToolButton {
                                id: rowSettings
                                objectName: "modelSettings-" + row.modelData
                                icon.name: "configure"
                                text: i18n("Settings for %1", row.modelData)
                                display: QQC2.AbstractButton.IconOnly
                                checkable: true
                                AssistantToolTip {
                                    text: i18n("Settings")
                                    visible: parent.hovered
                                }
                            }

                            ThemedControls.Button {
                                text: i18n("Test")
                                enabled: !section.testing
                                onClicked: section.test(row.modelData)
                            }

                            ThemedControls.ToolButton {
                                icon.name: "edit-delete"
                                text: i18n("Remove %1", row.modelData)
                                display: QQC2.AbstractButton.IconOnly
                                AssistantToolTip {
                                    text: i18n("Remove this AI")
                                    visible: parent.hovered
                                }
                                onClicked: section.remove(row.modelData)
                            }
                        }
                    }

                    // This model's own settings, under its row: the context size for a model on Happy Bot's
                    // engine (LocalEngine.qml), then everything stored for it (ModelDetails.qml), such as
                    // an online model's monthly spending limit.
                    Loader {
                        objectName: "modelSettingsPanel-" + row.modelData
                        Layout.fillWidth: true
                        active: rowSettings.checked
                        visible: active
                        sourceComponent: ColumnLayout {
                            spacing: Kirigami.Units.largeSpacing
                            LocalEngine {
                                id: rowEngine
                                Layout.fillWidth: true
                                page: section.page
                                name: row.modelData
                                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                                accent: section.accent
                            }
                            ModelDetails {
                                Layout.fillWidth: true
                                page: section.page
                                name: row.modelData
                                online: !row.local && row.entry?.own_server !== true
                                engine: rowEngine.available
                                ownServer: row.entry?.own_server === true
                                spent: section.costs[row.modelData]?.cost > 0 ? Number(section.costs[row.modelData].cost).toFixed(2) : ""
                            }
                        }
                    }

                    RowLayout {
                        visible: section.testedName === row.modelData && (section.testing || section.testResult.length > 0)
                        Layout.fillWidth: true

                        ThemedControls.BusyIndicator {
                            running: section.testing
                            visible: running
                            Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                            Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                        }

                        Kirigami.InlineMessage {
                            Layout.fillWidth: true
                            visible: !section.testing && section.testResult.length > 0
                            type: section.testPassed ? Kirigami.MessageType.Positive : Kirigami.MessageType.Warning
                            text: section.testResult
                        }
                    }

                    Kirigami.Separator {
                        Layout.fillWidth: true
                        visible: row.index < section.order.length - 1
                        opacity: 0.5
                    }
                }
            }
        }
    }
    Loader {
        Layout.fillWidth: true
        active: !section.guided && section.order.length > 0
        visible: active
        sourceComponent: yourModels
    }

    SettingsSection {
        appearance: section.page.settings?.ui
        Layout.fillWidth: true
        embedded: section.guided
        title: i18n("Add a model")
        iconName: "list-add"
        description: section.order.length === 0
            ? i18n("Choose a model on this computer or your own server, or connect an online service, to start chatting.")
            : ""

        ColumnLayout {
            visible: section.guided && section.adding === ""
            Layout.fillWidth: true
            spacing: Kirigami.Units.largeSpacing
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: section.activeName ? i18n("Current model: %1", section.activeName) : i18n("Where should your chats run?")
                font.weight: Font.DemiBold
            }
            SetupChoice {
                objectName: "setupChatDownload"
                visible: !section.localOnly && !!section.starterChat
                text: i18n("Download a local model")
                hint: i18n("Private chats on this computer")
                symbol: "download"
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                onClicked: section.adding = "download"
            }
            SetupChoice {
                objectName: "setupChatOnline"
                visible: !section.localOnly
                text: i18n("Connect an online service")
                hint: i18n("Your provider receives chats and may charge for use")
                symbol: "network-workgroup"
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                onClicked: section.adding = "online"
            }
            SetupChoice {
                objectName: "setupChatOwnServer"
                text: i18n("Use my own server")
                hint: i18n("A model on another computer you own: a home lab, NAS or rented server")
                symbol: "network-server"
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                onClicked: section.adding = "server"
            }
            SetupChoice {
                objectName: "setupChatExisting"
                text: i18n("Find a running local model")
                hint: i18n("Use an existing model server on this computer")
                symbol: "edit-find"
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                onClicked: { section.adding = "local"; section.scan(); }
            }
            QQC2.Label {
                visible: !!section.options && !section.starterChat
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: i18n("Happy Bot couldn't find a suitable model download for this computer.")
            }
        }

        SetupCheckBox {
            id: suggestions
            visible: !section.guided && section.options !== null
            text: i18n("Show suggestions for this computer")
            checked: section.order.length === 0
        }

        ColumnLayout {
            visible: section.options !== null && (section.guided ? section.adding === "download" : suggestions.checked)
            Layout.fillWidth: true

            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: !section.guided
                readonly property var info: section.options
                text: !info ? "" : info.available_gib === null ? i18n("%1 · Available memory unknown", info.os)
                    : i18n("%1 · %2 GiB RAM available · %3 CPU threads", info.os,
                           Number(info.available_gib).toLocaleString(Qt.locale(), "f", 1), info.threads)
            }
            QQC2.Label {
                visible: !section.guided && !!section.options?.gpu_name
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: section.options?.gpu_shared
                    ? i18n("Graphics: %1 can access shared system RAM. A compatible model server can use it for acceleration.", section.options.gpu_name)
                    : i18n("Graphics: %1. A compatible model server can use it for acceleration.", section.options?.gpu_name || "")
            }
            SetupCheckBox {
                id: moreChoices
                objectName: "otherStarterChoices"
                visible: section.guided && (section.fittingModels.length > 1 || (!!section.options?.lighter || !!section.options?.picture) && !section.fittingModels.length)
                text: i18n("Other model options")
            }
            SetupCheckBox {
                id: smaller
                visible: !section.fittingModels.length && (!section.guided || moreChoices.checked) && !section.showingFound && !!section.options?.lighter
                text: i18n("Prefer a smaller download")
            }
            SetupCheckBox {
                id: screenshots
                objectName: "preferScreenshotModel"
                visible: !section.fittingModels.length && (!section.guided || moreChoices.checked) && !section.showingFound && !!section.options?.picture && !section.preferredChat?.vision
                text: i18n("Choose a model that can read screenshots")
            }
            AssistantComboBox {
                objectName: "fittingModelPicker"
                Accessible.name: i18n("Models that fit this computer")
                Layout.fillWidth: true
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                visible: (!section.guided || moreChoices.checked) && !section.showingFound && section.fittingModels.length > 1
                enabled: !section.installingStarter
                model: section.fittingModels.map(item => item.vision
                    ? i18n("%1 · %2 GB · Reads pictures", item.model, item.download_gb)
                    : i18n("%1 · %2 GB · Text only", item.model, item.download_gb))
                currentIndex: section.fittingModels.findIndex(item => item.model === section.starterChat?.model)
                onActivated: index => section.selectedModel = section.fittingModels[index].model
            }
            QQC2.Label {
                visible: section.guided
                text: section.starterChat?.model === section.options?.chat?.model ? i18n("Recommended for this computer") : i18n("Your selection")
                font: Kirigami.Theme.smallFont
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                font.weight: Font.DemiBold
                font.pointSize: Kirigami.Theme.defaultFont.pointSize * (section.guided ? 1.55 : 1)
                objectName: "localModelSuggestion"
                text: section.guided ? (section.starterChat?.model || "")
                    : section.showingFound ? (section.found.length === 1 && section.found[0].models.length === 1
                    ? i18n("Available on this computer: %1", section.found[0].models[0].id)
                    : i18n("Choose a model from the local services found below"))
                    : section.starterChat ? i18n("Suggested download for a new local setup: %1", section.starterChat.model)
                    : section.localOnly ? i18n("Use an existing local model")
                    : i18n("Recommended: an online chat model")
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                readonly property var chat: section.starterChat
                text: chat?.split_gpu && !section.showingFound ? i18n("%1 GB download · About %2 GiB of memory, spread across up to %3 GPUs", chat.download_gb, chat.memory_gib, section.options.gpu_count)
                    : section.guided && chat ? i18n("%1 GB for the model · About %2 GiB of memory", chat.download_gb, chat.memory_gib)
                    : section.showingFound ? i18n("Use the model from its existing server below. The server manages CPU or GPU acceleration.")
                    : chat?.use_gpu && section.options?.shared_budget
                    ? i18n("The GPU uses shared system RAM. After reserving room for Plasma, about %1 GiB is available for this estimate. The download is %2 GB.", section.options.gpu_budget_gib, chat.download_gb)
                    : chat?.use_gpu ? i18n("Your graphics device has about %1 GiB of free video memory. This download is %2 GB.", section.options?.gpu_free_gib, chat.download_gb)
                    : chat ? i18n("This %1 GB download fits the available system RAM. Longer chats need more memory.", chat.download_gb)
                    : section.options?.ollama_supported === false ? i18n("On this architecture, use a compatible local server built for your CPU, or connect an online service if your privacy settings allow it.")
                    : section.options?.available_gib == null ? i18n("Happy Bot could not measure available RAM. Connect a service you already run, or choose an online model to avoid loading one here.")
                    : i18n("The suggested downloads need more memory, CPU capacity or disk space than is available. You can still connect an existing local service.")
            }
            QQC2.Label {
                visible: !section.guided && !section.showingFound && !!section.starterChat
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: i18n("Replies run on this computer without an account or usage fees. Allow about %1 GiB of memory for the model. Setup contacts Ollama for the weights.", section.starterChat?.memory_gib || 0)
                    + (section.options?.engine_download_gb > 0 ? " " + i18n("The local engine adds a %1 GB download from GitHub.", section.options.engine_download_gb) : "")
            }
            // What the recommended or selected model can do, and what no model here does.
            QQC2.Label {
                objectName: "starterCapabilities"
                visible: !section.showingFound && !!section.starterChat
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: section.canDo(section.starterChat)
            }
            QQC2.Label {
                objectName: "starterCapabilityNote"
                visible: !section.showingFound && !!section.starterChat
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                font: Kirigami.Theme.smallFont
                opacity: 0.8
                text: i18n("Every model here answers in text: none of them make pictures or listen to audio. Voice typing and Read aloud handle speech, so they work with any of them.")
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: section.guided
                text: section.options?.engine_download_gb > 0
                    ? i18n("Downloads from Ollama and GitHub, including a %1 GB engine. Your chats stay here.", section.options.engine_download_gb)
                    : i18n("Downloads from Ollama. Your chats stay on this computer.")
            }
            DownloadFolder {
                objectName: "localChatDownloadFolder"
                visible: !section.showingFound && !!section.starterChat && !section.localOnly && !section.installingStarter
                Layout.fillWidth: true
                page: section.page
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                accent: section.accent
                onMoved: section.optionsStale()
            }
            SetupButton {
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                primary: true
                objectName: "installLocalStarter"
                visible: !section.showingFound && !!section.starterChat && !section.localOnly
                enabled: !section.installingStarter
                icon.name: "download"
                text: section.guided ? i18n("Download and set up") : i18n("Set up local chat")
                onClicked: {
                    section.starterJob = {state:"working", message:i18n("Starting setup…")};
                    section.starterRequest("POST", "/models/starter", {model:section.starterChat.model});
                }
            }
            QQC2.Label {
                visible: !!section.starterJob.message
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: section.starterJob.message || ""
            }
            RowLayout {
                visible: section.installingStarter
                Layout.fillWidth: true
                ThemedControls.ProgressBar {
                    Layout.fillWidth: true
                    indeterminate: !section.starterJob.total
                    to: Math.max(1, section.starterJob.total || 1)
                    value: section.starterJob.completed || 0
                }
                ThemedControls.Button {
                    text: i18n("Stop setup")
                    onClicked: section.starterRequest("POST", "/models/starter/stop", {})
                }
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: !section.guided
                text: section.localOnly ? i18n("Local only is on. You can use a model already on this computer.")
                    : i18n("Online services use little local memory. Choose Online service below to create an API key and pick a model. Your requests go to that provider and usage may cost money.")
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: !section.guided
                text: {
                    const info = section.options;
                    if (section.localOnly) return i18n("Local only is on. Using offline recommendations.");
                    if (section.refreshingCatalog) return i18n("Checking for updated recommendations…");
                    const date = info?.catalog_checked ? new Date(info.catalog_checked * 1000).toLocaleDateString(Qt.locale()) : "";
                    if (info?.catalog_failed) return date ? i18n("Update unavailable. Using recommendations last checked %1.", date)
                                                         : i18n("Update unavailable. Using the included recommendations.");
                    if (info?.catalog_source === "registry") return i18n("Model downloads verified %1. Using the last available recommendation list.", date);
                    return date ? i18n("Recommendations checked %1.", date) : i18n("Using the included recommendations.");
                }
            }
            ThemedControls.Button {
                visible: !section.guided && !section.localOnly
                enabled: !section.refreshingCatalog
                text: i18n("Check for updated recommendations")
                onClicked: section.refreshCatalog()
            }
        }

        Flow {
            visible: !section.guided
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing

            ThemedControls.Button {
                text: i18n("Find a running local model")
                icon.name: "edit-find"
                enabled: !section.scanning
                onClicked: {
                    section.adding = "local";
                    section.scan();
                }
            }

            ThemedControls.Button {
                objectName: "ownServerButton"
                text: i18n("My own server…")
                icon.name: "network-server"
                checkable: true
                checked: section.adding === "server"
                onToggled: section.adding = checked ? "server" : ""
            }

            ThemedControls.Button {
                visible: !section.localOnly
                text: i18n("Online service…")
                icon.name: "network-workgroup"
                checkable: true
                checked: section.adding === "online"
                onToggled: section.adding = checked ? "online" : ""
            }

            ThemedControls.BusyIndicator {
                running: section.scanning
                visible: running
                height: Kirigami.Units.iconSizes.smallMedium
                width: height
            }
        }

        QQC2.Label {
            visible: section.guided && section.scanning
            text: i18n("Looking for running local models…")
        }
        QQC2.Label {
            visible: section.adding === "local" && section.scanned && !section.scanning && section.found.length === 0
            text: i18n("No models found. Turn on the local API server in your model app, then search again. If the server needs a key, connect by address.")
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: Kirigami.Theme.disabledTextColor
        }

        Flow {
            Layout.fillWidth: true
            visible: section.adding === "local" && !section.scanning
            spacing: Kirigami.Units.smallSpacing
            SetupButton {
                objectName: "rescanModels"
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                visible: section.guided
                enabled: !section.setupBusy
                text: i18n("Search again")
                icon.name: "edit-find"
                onClicked: section.scan()
            }
            SetupButton {
                id: manualConnection
                objectName: "connectModelByAddress"
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                enabled: !section.setupBusy
                checkable: true
                text: i18n("Connect by address and key")
            }
        }

        Loader {
            objectName: "ownServerLoader"
            Layout.fillWidth: true
            active: section.adding === "server"
            visible: active
            sourceComponent: OwnServerForm {
                client: section.page.client
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                busy: section.usingKey !== ""
                manualOrder: !section.automatic
                onSubmitted: (body, job) => section.use(body, job, "server")
            }
        }

        Loader {
            Layout.fillWidth: true
            active: section.adding === "local" && manualConnection.checked
            visible: active
            sourceComponent: ModelConnectionForm {
                accent: section.accent
                nativeLook: !(section.page.settings?.ui?.robot_mascot ?? true)
                busy: section.usingKey !== ""
                manualOrder: !section.automatic
                localOnly: section.localOnly
                onSubmitted: (body, job) => section.use(body, job, "manual")
            }
        }

        ColumnLayout {
            visible: section.adding === "local" && section.found.length > 0
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing

            QQC2.Label {
                visible: !section.automatic
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: i18n("The default model is the first one Happy Bot tries when you haven’t chosen a model for the chat.")
            }

            // One row per model a local service has loaded. A service that lists more
            // models than it has loaded (a catalogue) gets a switch to show them all.
            Repeater {
                model: section.found

                ColumnLayout {
                    id: service

                    required property var modelData
                    property bool showAll: false
                    readonly property var others: modelData.models.filter(item => !item.loaded)

                    Layout.fillWidth: true
                    spacing: 0

                    Repeater {
                        model: service.showAll ? service.modelData.models : service.modelData.models.filter(item => item.loaded)

                        RowLayout {
                            id: offer

                            required property var modelData
                            readonly property string key: service.modelData.base_url + "|" + modelData.id
                            readonly property string configuredName: section.modelNames.find(name => {
                                const entry = section.models[name];
                                return entry.model === offer.modelData.id
                                    && section.serviceRoot(entry.base_url) === section.serviceRoot(service.modelData.base_url);
                            }) || ""
                            readonly property bool isDefault: configuredName !== "" && configuredName === section.activeName

                            Layout.fillWidth: true
                            spacing: Kirigami.Units.smallSpacing

                            Kirigami.Icon {
                                source: "computer"
                                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                                Layout.preferredHeight: Kirigami.Units.iconSizes.small
                            }

                            ColumnLayout {
                                spacing: 0
                                Layout.fillWidth: true

                                QQC2.Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideMiddle
                                    text: offer.modelData.id
                                    opacity: offer.modelData.loaded ? 1 : 0.6
                                }

                                QQC2.Label {
                                    text: offer.modelData.loaded ? i18n("port %1", service.modelData.port) : i18n("not loaded")
                                    font: Kirigami.Theme.smallFont
                                    opacity: 0.6
                                }
                            }

                            ThemedControls.Button {
                                visible: !section.automatic
                                objectName: "defaultModelButton"
                                text: offer.isDefault ? i18n("Default model")
                                    : offer.configuredName ? i18n("Make default") : i18n("Add as default")
                                enabled: !offer.isDefault && section.usingKey === ""
                                onClicked: section.use({ base_url: service.modelData.base_url, model: offer.modelData.id },
                                                       "main", offer.key)
                            }

                            ThemedControls.Button {
                                visible: section.automatic || (!offer.configuredName && section.order.length > 0)
                                text: offer.configuredName ? i18n("Already added") : i18n("Add model")
                                enabled: !offer.configuredName && section.usingKey === ""
                                onClicked: section.use({ base_url: service.modelData.base_url, model: offer.modelData.id },
                                                       "none", offer.key)
                            }

                            ThemedControls.BusyIndicator {
                                running: section.usingKey === offer.key
                                visible: running
                                Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                                Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                            }
                        }
                    }

                    SetupCheckBox {
                        visible: service.others.length > 0
                        text: i18np("Show %1 more model this service can load", "Show %1 more models this service can load",
                                    service.others.length)
                        checked: service.showAll
                        onToggled: service.showAll = checked
                    }
                }
            }
        }

        Loader {
            id: onlineLoader
            Layout.fillWidth: true
            active: section.adding === "online" && !section.localOnly
            visible: active
            sourceComponent: OnlineModelChooser {
                guided: section.guided
                page: section.page
                onAdded: (name, message) => {
                    section.testedName = "";
                    section.showResult(true, message);
                    section.configured();
                    section.adding = "";
                    section.page.reload();
                }
            }
        }

        Kirigami.InlineMessage {
            Layout.fillWidth: true
            visible: section.testedName === "" && section.testResult.length > 0
            type: section.testPassed ? Kirigami.MessageType.Positive : Kirigami.MessageType.Warning
            text: section.testResult
        }
    }
    Loader {
        objectName: "wizardYourModels"
        Layout.fillWidth: true
        Layout.topMargin: Kirigami.Units.largeSpacing
        active: section.guided && section.adding === "" && section.order.length > 0
        visible: active
        sourceComponent: yourModels
    }
}

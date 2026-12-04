// SPDX-License-Identifier: MIT
pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami

ColumnLayout {
    id: form
    required property var setup
    required property color accent
    required property bool nativeLook
    readonly property bool ready: setup.modelNames.length > 0
    readonly property var recommended: ready ? setup.options?.chat : setup.routerDownload
    readonly property var alternatives: setup.fittingModels.filter(item => !ready || !setup.modelNames.some(
        name => setup.isLocal(setup.models[name].base_url) && setup.models[name].model === item.model))
    property string selectedModel: ""
    property bool browsing: false
    function closeBrowser() { browsing = false; browseButton.forceActiveFocus(); }
    readonly property var choice: alternatives.find(item => item.model === selectedModel) || recommended
    onReadyChanged: { browsing = false; selectedModel = ""; }
    readonly property bool stronger: ready && !!setup.routerName && !!choice
        && !setup.modelNames.some(name => setup.isLocal(setup.models[name].base_url)
                                          && setup.models[name].model === choice.model)
        && setup.fittingModels.some(item => item.model === setup.models[setup.routerName]?.model
                                            && item.download_gb < choice.download_gb)
    readonly property bool canInstall: !!choice && (!setup.localOnly || (choice.downloaded && setup.options?.engine_download_gb === 0))
    readonly property var profile: setup.models[setup.routerName || setup.activeName]?.routing_profile
    readonly property real downloadSize: Number(choice?.downloaded ? 0 : choice?.download_gb || 0) + Number(ready ? 0 : setup.options?.engine_download_gb || 0)

    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font.weight: Font.DemiBold
        text: form.setup.installingStarter ? i18n("Setting up local chat…")
            : form.ready ? i18n("Chat is ready")
            : i18n("Ask questions and do everyday tasks on this computer.")
    }
    QQC2.Label {
        visible: form.ready && (!!form.profile?.warm_first_text_ms || !!form.profile?.cold_first_text_ms) && !form.setup.installingStarter
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: form.profile?.cold_first_text_ms && form.profile?.warm_first_text_ms
            ? i18n("Time to first words in setup: %1 s when starting, %2 s when already loaded.",
                   (form.profile.cold_first_text_ms / 1000).toFixed(1), (form.profile.warm_first_text_ms / 1000).toFixed(1))
            : form.profile?.cold_first_text_ms ? i18n("Time to first words when starting chat: %1 s.", (form.profile.cold_first_text_ms / 1000).toFixed(1))
            : i18n("Time to first words with chat already loaded: %1 s.", ((form.profile?.warm_first_text_ms || 0) / 1000).toFixed(1))
    }
    SetupChoice {
        id: install
        objectName: "simpleLocalSetup"
        visible: !form.setup.installingStarter && form.canInstall && (!form.ready || form.stronger || (!!form.selectedModel && !!form.setup.routerName))
        enabled: !form.setup.deletingModel
        text: form.choice?.model !== form.recommended?.model
            ? (form.ready ? i18n("Add selected model") : i18n("Set up selected local assistant"))
            : form.ready ? i18n("Add a stronger model for harder questions") : i18n("Set up recommended local assistant")
        hint: (form.downloadSize > 0
            ? i18n("%1 · %2 GB to download.", form.choice?.model || "", Number(form.downloadSize.toFixed(1)))
            : i18n("%1 is already downloaded.", form.choice?.model || "")) + " "
            + (form.ready ? i18n("Optional. Your everyday assistant will ask it for help when needed.")
                          : i18n("Runs on this computer. It can use the tools you set up to search, open apps, and create tasks."))
        symbol: form.downloadSize > 0 ? "download" : "dialog-ok"
        accent: form.accent
        nativeLook: form.nativeLook
        onClicked: {
            const body = {model:form.choice.model};
            if (form.ready) body.specialist = true;
            else body.router = true;
            form.setup.starterJob = {state:"working", message:i18n("Preparing local chat…")};
            form.setup.starterRequest("POST", "/models/starter", body);
        }
    }
    ThemedControls.Button {
        objectName: "restoreRecommendedModel"
        visible: !form.setup.installingStarter && !!form.selectedModel && form.choice?.model !== form.recommended?.model
        text: i18n("Use recommendation")
        onClicked: { form.selectedModel = ""; install.forceActiveFocus(); }
    }
    ThemedControls.Button {
        id: browseButton
        objectName: "browseChatModels"
        visible: !form.setup.installingStarter && (!form.ready || !!form.setup.routerName) && form.alternatives.length > 0
        enabled: !form.setup.deletingModel
        text: form.browsing ? i18n("Close browser") : i18n("Browse models")
        icon.name: "edit-find"
        onClicked: form.browsing = !form.browsing
    }
    Loader {
        Layout.fillWidth: true
        active: browseButton.visible && form.browsing
        visible: active
        sourceComponent: ChatModelBrowser {
            models: form.alternatives
            recommended: form.recommended
            everydayModel: form.setup.options?.quick?.model || form.setup.options?.chat?.model || ""
            generalModel: form.setup.options?.chat?.model || ""
            accent: form.accent
            nativeLook: form.nativeLook
            onSelected: name => {
                form.selectedModel = name;
                form.browsing = false;
                install.forceActiveFocus();
            }
        }
    }
    QQC2.Label {
        visible: !form.ready && !!form.setup.options && !form.canInstall && !form.setup.installingStarter
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: form.setup.localOnly ? i18n("Downloads are turned off. In Settings → Chat Models you can connect an existing local service.")
                                   : i18n("A local download won’t fit this computer right now. Open Settings → Chat Models to connect another service.")
    }
    QQC2.Label {
        objectName: "simpleSetupProgress"
        visible: form.setup.installingStarter || form.setup.starterJob.state === "failed"
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: form.setup.starterJob.message || ""
    }
    ThemedControls.ProgressBar {
        Layout.fillWidth: true
        visible: form.setup.installingStarter
        indeterminate: !form.setup.starterJob.total
        to: Math.max(1, form.setup.starterJob.total || 1)
        value: form.setup.starterJob.completed || 0
    }
    ThemedControls.Button {
        visible: form.setup.installingStarter
        text: i18n("Stop setup")
        onClicked: form.setup.starterRequest("POST", "/models/starter/stop", {})
    }
    InstalledChatModels {
        Layout.fillWidth: true
        setup: form.setup
        accent: form.accent
        nativeLook: form.nativeLook
    }
}

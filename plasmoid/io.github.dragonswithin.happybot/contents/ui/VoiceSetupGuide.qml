// SPDX-License-Identifier: MIT
pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

ColumnLayout {
    id: guide
    property var options: null
    required property color accent
    required property bool nativeLook
    property bool compact: false
    property bool localOnly: false
    property bool busy: false
    readonly property bool tiny: options?.speech_model !== "base" || lighter.checked
    signal chooseModel()
    signal findService()
    signal prepare(string size)

    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font.weight: Font.DemiBold
        text: i18n("Dictate on this computer")
    }
    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: guide.options?.speech_tight
            ? i18n("Memory is tight. Close some applications before trying Whisper Tiny, or use a transcription service.")
            : guide.tiny
            ? i18n("Whisper Tiny is the lightest starter. It downloads about 75 MiB and uses roughly 273 MB during transcription.")
            : i18n("Whisper Base is a good fit for this computer. It downloads about 142 MiB and uses roughly 388 MB during transcription.")
    }
    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        visible: !guide.compact
        text: i18n("Your audio stays here. The model loads only while transcribing and works on a CPU. The suggested model supports multiple languages.")
    }
    SetupCheckBox {
        id: lighter
        visible: guide.options?.speech_model === "base"
        enabled: !guide.busy
        text: i18n("Use the smaller Tiny model")
    }
    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: guide.options?.whisper_cli ? i18n("Happy Bot will reuse your installed speech engine.")
            : i18n("Setup downloads a private CPU speech engine from PyPI. The speech model comes from Hugging Face.")
    }
    Flow {
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing
        SetupButton {
            accent: guide.accent
            nativeLook: guide.nativeLook
            primary: true
            objectName: "prepareDictation"
            enabled: !guide.busy
            text: guide.busy ? i18n("Setting up…") : i18n("Set up on-device dictation")
            icon.name: "download"
            onClicked: guide.prepare(guide.tiny ? "tiny" : "base")
        }
        ThemedControls.Button {
            objectName: "chooseSpeechModel"
            visible: !guide.compact
            text: i18n("Choose and test model file…")
            icon.name: "document-open"
            enabled: !guide.busy
            onClicked: guide.chooseModel()
        }
    }
    QQC2.Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        visible: !guide.compact
        text: guide.localOnly ? i18n("Local only is on. Choose a model file already on disk, or connect a local transcription service.")
            : i18n("You can also use a speech service already running on this computer. Custom and hosted transcription services are under Advanced → Custom speech input.")
    }
    ThemedControls.Button {
        visible: !guide.compact
        text: i18n("Find a local speech service")
        onClicked: guide.findService()
    }
}

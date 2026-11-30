/* SPDX-License-Identifier: MIT */
pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import org.kde.kirigami as Kirigami

/**
 * Where the large downloads go (src/happy_bot/download_storage.py): the offline
 * library's archives and the local chat engine with its models. One line,
 * "Saves to … · N GB free · Change…", beside the big Download buttons on the
 * setup wizard's Offline library step (OfflineLibrarySetup.qml) and Chat step
 * (SetupModels.qml); the folder is chosen only there.
 *
 * It reads the folder in use, its free space and what it already holds from
 * `GET /storage`. "Change…" opens a folder chooser; the folder picked is
 * checked first (`POST /storage/check`), which refuses a sync folder or one
 * Happy Bot cannot write and warns about a removable or network drive, and
 * only "Use this folder" changes it (`POST /storage`). What is already
 * downloaded then moves there in the daemon's background: a progress bar and
 * Stop show here, refreshed each second until the move ends, and `moved`
 * tells the owner to read its settings and free space again. "Use Happy Bot's
 * own folder" (shown once another folder is in use) goes back to the default. Sizes are in GB (10⁹ bytes).
 * `page` is the owner's DaemonSettings.qml store, whose client makes the
 * requests; nothing here saves settings itself.
 */
ColumnLayout {
    id: storage
    required property var page
    property bool nativeLook: false
    property color accent: Kirigami.Theme.highlightColor
    signal moved()

    property var info: null  // GET /storage
    property var pending: null  // a folder checked and waiting for "Use this folder"
    property string failure: ""
    property string dismissed: ""  // the move result the user closed
    readonly property var move: info?.move || ({state: "idle"})
    readonly property bool moving: move.state === "moving"
    readonly property string shownFolder: info ? (info.folder || info.default_folder) : ""
    readonly property string result: ["done", "failed"].includes(move.state) ? (move.message || "") : ""
    spacing: Kirigami.Units.smallSpacing

    function gigabytes(bytes) {
        return Math.max(0.1, Math.round((bytes || 0) / 1e8) / 10);
    }
    function refresh() {
        page.client.request("GET", "/storage", null, data => {
            const wasMoving = storage.moving;
            storage.info = data;
            if (wasMoving && data.move?.state !== "moving") {
                storage.page.reload();
                storage.moved();
            }
        }, data => { storage.failure = data.error || i18n("Could not read where downloads are saved."); });
    }
    function check(path) {
        failure = "";
        pending = null;
        page.client.request("POST", "/storage/check", {folder: path}, data => {
            if (data.ok) storage.pending = data;
            else storage.failure = data.problem || i18n("That folder cannot be used.");
        }, data => { storage.failure = data.error || i18n("That folder cannot be used."); });
    }
    function use(path) {
        pending = null;
        failure = "";
        dismissed = "";
        page.client.request("POST", "/storage", {folder: path}, data => {
            storage.info = Object.assign({}, storage.info, {move: data.move});
            if (data.move?.state !== "moving") storage.refresh();
        }, data => { storage.failure = data.error || i18n("The folder could not be changed."); });
    }
    Component.onCompleted: refresh()

    Timer {
        interval: 1000
        repeat: true
        running: storage.moving && storage.visible
        onTriggered: storage.refresh()
    }

    Dialogs.FolderDialog {
        // A chooser is an ordinary window: belong to Happy Bot's own window, and let it step below
        // the chooser while open (PositionedWindow.qml). Not set by default for a dialog inside an item.
        parentWindow: storage.Window.window
        onVisibleChanged: parentWindow?.chooserVisible?.(visible)
        id: picker
        title: i18n("Choose where large downloads are saved")
        onAccepted: storage.check(decodeURIComponent(String(selectedFolder).replace(/^file:\/\//, "")))
    }

    // One line beside a Download button.
    RowLayout {
        visible: !!storage.info
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing
        QQC2.Label {
            objectName: "downloadFolderLine"
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            font: Kirigami.Theme.smallFont
            opacity: 0.8
            text: i18n("Saves to %1 · %2 GB free", storage.shownFolder, storage.gigabytes(storage.info?.free))
        }
        ThemedControls.Button {
            objectName: "changeDownloadFolder"
            text: i18n("Change…")
            enabled: !storage.moving
            onClicked: picker.open()
        }
        ThemedControls.Button {
            objectName: "defaultDownloadFolder"
            visible: !!storage.info?.folder
            text: i18n("Use Happy Bot's own folder")
            enabled: !storage.moving
            onClicked: storage.check("")
        }
    }
    QQC2.Label {
        visible: !!storage.info?.warning
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font: Kirigami.Theme.smallFont
        color: Kirigami.Theme.neutralTextColor
        text: storage.info?.warning || ""
    }

    // A folder picked and checked, waiting for the user's yes.
    ColumnLayout {
        objectName: "downloadFolderConfirm"
        visible: !!storage.pending
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing
        QQC2.Label {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            font.weight: Font.DemiBold
            text: i18n("Save large downloads in %1? %2 GB free there.",
                       storage.pending?.folder || storage.info?.default_folder || "", storage.gigabytes(storage.pending?.free))
        }
        QQC2.Label {
            visible: !!storage.pending?.warning
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: Kirigami.Theme.neutralTextColor
            text: storage.pending?.warning || ""
        }
        QQC2.Label {
            visible: (storage.info?.used_bytes || 0) > 0
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            font: Kirigami.Theme.smallFont
            text: i18n("What is already downloaded (%1 GB) moves there. On another drive this copies it, which can take a while.",
                       storage.gigabytes(storage.info?.used_bytes))
        }
        RowLayout {
            SetupButton {
                objectName: "useDownloadFolder"
                accent: storage.accent
                nativeLook: storage.nativeLook
                primary: true
                text: i18n("Use this folder")
                onClicked: storage.use(storage.pending.folder)
            }
            ThemedControls.Button {
                text: i18n("Cancel")
                onClicked: storage.pending = null
            }
        }
    }

    // A move under way.
    RowLayout {
        visible: storage.moving
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing
        ThemedControls.ProgressBar {
            Layout.fillWidth: true
            from: 0
            to: Math.max(1, storage.move.total_bytes || 1)
            value: storage.move.done_bytes || 0
            indeterminate: !(storage.move.total_bytes > 0)
        }
        ThemedControls.Button {
            text: i18n("Stop")
            icon.name: "media-playback-stop"
            onClicked: storage.page.client.request("POST", "/storage/cancel", {}, data => { storage.info = data; }, () => {})
        }
    }
    QQC2.Label {
        visible: storage.moving
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font: Kirigami.Theme.smallFont
        text: i18n("Moving %1 of %2 GB. It carries on if you close this window.",
                   storage.gigabytes(storage.move.done_bytes), storage.gigabytes(storage.move.total_bytes))
    }

    ClosableMessage {
        objectName: "downloadFolderResult"
        Layout.fillWidth: true
        message: storage.result !== storage.dismissed ? storage.result : ""
        type: storage.move.state === "failed" ? Kirigami.MessageType.Error : Kirigami.MessageType.Positive
        onDismissed: storage.dismissed = storage.result
    }
    ClosableMessage {
        objectName: "downloadFolderProblem"
        Layout.fillWidth: true
        message: storage.failure
        type: Kirigami.MessageType.Error
        onDismissed: storage.failure = ""
    }
}

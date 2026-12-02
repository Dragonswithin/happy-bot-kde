/* SPDX-License-Identifier: MIT */
pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

/**
 * Lock, sleep, log out, restart and shut down, as one row of buttons under the quick settings
 * (QuickSettings.qml), so the launcher's power buttons are not needed; not on Home (the
 * maintainer, 2026-11-30). Each sends `POST /quick-settings/session`
 * (src/happy_bot/quick_settings.py ``session``). Log out, restart and shut down close every application,
 * so they first turn the row into "Restart now? Restart / Cancel" (`confirming`) and only the second press
 * sends them, with `confirmed`. Each button names itself under its icon and they stand apart, so a finger
 * reads what it presses and does not hit the neighbour (roadmap Phase 27). A refusal shows in place. `client` is anything with
 * `request(method, path, body, ok, fail)`.
 */
ColumnLayout {
    id: row
    required property var client
    property string confirming: ""  // the action waiting for "Are you sure?", or ""
    property string problem: ""
    spacing: Kirigami.Units.smallSpacing

    readonly property var actions: [
        { id: "lock", label: i18n("Lock"), icon: "system-lock-screen" },
        { id: "suspend", label: i18n("Sleep"), icon: "system-suspend" },
        { id: "logout", label: i18n("Log out"), icon: "system-log-out", confirm: i18n("Log out now? Open applications close.") },
        { id: "restart", label: i18n("Restart"), icon: "system-reboot", confirm: i18n("Restart now? Open applications close.") },
        { id: "shutdown", label: i18n("Shut down"), icon: "system-shutdown", confirm: i18n("Shut down now? Open applications close.") }
    ]
    readonly property var waiting: actions.find(action => action.id === confirming) || null

    function send(action, confirmed) {
        row.problem = "";
        row.client.request("POST", "/quick-settings/session", { action, confirmed }, data => {
            row.confirming = "";
        }, data => {
            row.confirming = "";
            row.problem = data?.error || i18n("That did not work.");
        });
    }
    function press(action) {
        if (action.confirm) row.confirming = action.id;
        else row.send(action.id, false);
    }

    RowLayout {
        objectName: "powerButtons"
        visible: !row.waiting
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing
        Repeater {
            model: row.actions
            ThemedControls.ToolButton {
                required property var modelData
                objectName: "power-" + modelData.id
                Layout.fillWidth: true
                icon.name: modelData.icon
                text: modelData.label
                display: QQC2.AbstractButton.TextUnderIcon
                Accessible.name: modelData.label
                onClicked: row.press(modelData)
            }
        }
    }
    RowLayout {
        objectName: "powerConfirm"
        visible: !!row.waiting
        Layout.fillWidth: true
        QQC2.Label {
            Layout.fillWidth: true
            text: row.waiting ? row.waiting.confirm : ""
            wrapMode: Text.Wrap
        }
        ThemedControls.Button {
            objectName: "powerConfirmYes"
            text: row.waiting ? row.waiting.label : ""
            icon.name: row.waiting ? row.waiting.icon : ""
            onClicked: row.send(row.confirming, true)
        }
        ThemedControls.Button {
            objectName: "powerConfirmNo"
            text: i18n("Cancel")
            onClicked: row.confirming = ""
        }
    }
    QQC2.Label {
        objectName: "powerProblem"
        visible: row.problem.length > 0
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        color: Kirigami.Theme.negativeTextColor
        text: row.problem
    }
}

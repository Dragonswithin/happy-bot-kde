// SPDX-License-Identifier: MIT
pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import org.kde.kcmutils as KCM
import org.kde.kirigami as Kirigami
import org.kde.kquickcontrols
import org.kde.plasma.plasmoid

KCM.SimpleKCM {
    id: page
    property string cfg_daemonUrl: ""
    property bool unsavedChanges: false

    Component.onCompleted: {
        SharedUiPreferences.configuredUrl = cfg_daemonUrl || "";
        SharedUiPreferences.read();
    }

    function saveConfig() {
        Plasmoid.globalShortcut = hotkey.keySequence;
        page.unsavedChanges = false;
    }

    Kirigami.FormLayout {
        readonly property var controlAppearance: SharedUiPreferences.ui

        KeySequenceItem {
            id: hotkey
            Kirigami.FormData.label: i18n("Open Happy Bot:")
            ThemedControls.EmbeddedButtons { host: hotkey }
            keySequence: Plasmoid.globalShortcut
            patterns: ShortcutPattern.Modifier | ShortcutPattern.ModifierAndKey
            onKeySequenceModified: page.unsavedChanges = keySequence !== Plasmoid.globalShortcut
        }
        Flow {
            id: readyShortcuts
            objectName: "readyShortcuts"
            Kirigami.FormData.label: i18n("Or choose:")
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing
            Repeater {
                model: ["Meta+H", "Meta+Shift+Space", "Ctrl+Alt+H"]
                ThemedControls.Button {
                    required property string modelData
                    text: modelData
                    onClicked: {
                        hotkey.keySequence = modelData;
                        page.unsavedChanges = hotkey.keySequence !== Plasmoid.globalShortcut;
                    }
                }
            }
        }

        ThemedControls.Button {
            objectName: "rewriteShortcut"
            Kirigami.FormData.label: i18n("Rewrite selected text:")
            text: i18n("Change shortcut…")
            Accessible.name: i18n("Change the Rewrite selected text shortcut")
            icon.name: "input-keyboard-symbolic"
            onClicked: KCM.KCMLauncher.openSystemSettings("kcm_keys", ["happy-bot-shortcuts.desktop"])
        }
    }
}

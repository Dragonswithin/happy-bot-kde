/*
    SPDX-License-Identifier: MIT
*/

pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts

import org.kde.kcmutils as KCM
import org.kde.kirigami as Kirigami

KCM.SimpleKCM {
    ColumnLayout {
        readonly property var controlAppearance: store.settings?.ui
        spacing: Kirigami.Units.largeSpacing
        DaemonSettings {
            id: store
            Layout.fillWidth: true
        }
        AdvancedModels {
            Layout.fillWidth: true
            visible: store.ready
            page: store
        }
        SetupVoice {
            Layout.fillWidth: true
            visible: store.ready
            advanced: true
            page: store
        }
        AdvancedTools {
            Layout.fillWidth: true
            visible: store.ready
            page: store
        }
        SkynetSection {
            visible: store.ready
            page: store
        }
    }
}

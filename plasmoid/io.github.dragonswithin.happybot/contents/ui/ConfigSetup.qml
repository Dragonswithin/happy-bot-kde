/*
    SPDX-License-Identifier: MIT
*/

pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts

import org.kde.kcmutils as KCM
import org.kde.kirigami as Kirigami

/**
 * "Setup" page of the app's settings dialog (contents/config/config.qml):
 * which features are set up, each opening the setup wizard on its step, and
 * the setup check (SetupOverview.qml). Setting things up happens only in the
 * wizard.
 *
 * The settings belong to the daemon: DaemonSettings.qml loads them, shows
 * the status line, and is handed to SetupOverview.qml as its `page`.
 */
KCM.SimpleKCM {
    id: setup
    // Plasma Desktop appends its single widget-activation page to the app's categories.
    // Setup opens first. Remove that duplicate only in this Happy Bot app settings window.
    Component.onCompleted: Qt.callLater(function() {
        for (let item = setup.parent; item; item = item.parent) {
            const model = item.globalConfigModel;
            if (!model) continue;
            for (let i = 0; i < model.count; ++i) {
                if (String(model.get(i).source).endsWith("/ConfigurationShortcuts.qml")) {
                    model.removeCategoryAt(i);
                    return;
                }
            }
        }
    })

    ColumnLayout {
        readonly property var controlAppearance: store.settings?.ui
        spacing: Kirigami.Units.largeSpacing

        DaemonSettings {
            id: store
            Layout.fillWidth: true
        }

        SetupOverview {
            Layout.fillWidth: true
            visible: store.ready
            page: store
        }
    }
}

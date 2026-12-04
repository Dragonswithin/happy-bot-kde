// SPDX-License-Identifier: MIT
pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import org.kde.kcmutils as KCM
import org.kde.kirigami as Kirigami

KCM.SimpleKCM {
    id: page
    property alias client: store.client
    readonly property var storeRef: store
    property bool saving: false
    readonly property int notifyAfter: store.settings?.agent?.notify_after_seconds ?? 60

    function setNudge(key, on) {
        saving = true;
        store.client.request("POST", "/ui", {changes: {[key]: on}}, data => {
            store.settings = Object.assign({}, store.settings, {ui: data.ui});
            store.report(i18n("Saved."), false);
            page.saving = false;
        }, data => {
            store.report(data.error || i18n("That could not be saved"), true);
            store.reload();
            page.saving = false;
        });
    }

    function setNotifyAfter(seconds) {
        if (seconds === notifyAfter) return;
        saving = true;
        store.save(settings => settings.agent.notify_after_seconds = seconds,
                   () => page.saving = false, () => page.saving = false);
    }

    ColumnLayout {
        readonly property var controlAppearance: store.settings?.ui
        spacing: Kirigami.Units.largeSpacing
        DaemonSettings { id: store; Layout.fillWidth: true }

        SettingsSection {
            visible: store.ready
            enabled: !page.saving
            Layout.fillWidth: true
            appearance: store.settings?.ui
            title: i18n("System nudges")
            iconName: "preferences-desktop-notification"
            description: i18n("Choose which conditions Happy Bot flags on its icon and on Home.")

            SetupCheckBox {
                id: master
                objectName: "mascot_nudges"
                text: i18n("Show helpful nudges")
                checked: store.settings?.ui?.mascot_nudges !== false
                onToggled: page.setNudge(objectName, checked)
            }
            Repeater {
                model: [
                    {key: "nudge_updates", label: i18n("Software updates available")},
                    {key: "nudge_restart", label: i18n("Restart needed")},
                    {key: "nudge_battery", label: i18n("Low battery")},
                    {key: "nudge_disk", label: i18n("Low disk space")}
                ]
                SetupCheckBox {
                    required property var modelData
                    objectName: modelData.key
                    text: modelData.label
                    Layout.leftMargin: Kirigami.Units.largeSpacing
                    enabled: master.checked
                    checked: store.settings?.ui?.[modelData.key] !== false
                    onToggled: page.setNudge(modelData.key, checked)
                }
            }
        }

        SettingsSection {
            visible: store.ready
            enabled: !page.saving
            Layout.fillWidth: true
            appearance: store.settings?.ui
            title: i18n("Hardware alerts")
            iconName: "utilities-system-monitor"
            description: i18n("Show desktop notifications when a sensor or drive reports a problem.")
            SetupCheckBox {
                objectName: "notify_temperature"
                text: i18n("Temperature alarms and hardware limits")
                checked: store.settings?.ui?.notify_temperature !== false
                onToggled: page.setNudge(objectName, checked)
            }
            SetupCheckBox {
                objectName: "notify_smart"
                text: i18n("Drive health warnings and new SMART errors")
                checked: store.settings?.ui?.notify_smart !== false
                onToggled: page.setNudge(objectName, checked)
            }
            ThemedControls.Button {
                id: configureSensors
                objectName: "configureSensors"
                text: checked ? i18n("Close sensor settings") : i18n("Adjust sensor readings and alarms…")
                checkable: true
            }
            Loader {
                Layout.fillWidth: true
                active: configureSensors.checked
                visible: active
                sourceComponent: SensorAlertSettings {
                    store: page.storeRef
                    onApplyRule: (key, rule) => page.setNudge("sensor_rules", {[key]:rule})
                }
            }
        }

        SettingsSection {
            visible: store.ready
            enabled: !page.saving
            appearance: store.settings?.ui
            Layout.fillWidth: true
            title: i18n("Completed requests")
            iconName: "preferences-desktop-notification"

            SetupCheckBox {
                id: notifyWhenDone
                objectName: "notifyWhenDone"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: i18n("Notify me when a long request finishes")
                checked: page.notifyAfter > 0
                // Off is stored as 0 seconds; on again starts from the daemon's default, a minute.
                onToggled: page.setNotifyAfter(checked ? 60 : 0)
            }

            Kirigami.FormLayout {
                Layout.fillWidth: true

                ThemedControls.SpinBox {
                    wheelEnabled: false  // scrolling the page must not change it (KDE's style turns the wheel on)
                    Kirigami.FormData.label: i18n("After:")
                    visible: notifyWhenDone.checked
                    from: 1
                    to: 3600
                    stepSize: 10
                    value: page.notifyAfter || 60
                    textFromValue: (value, locale) => i18np("%1 second", "%1 seconds", value)
                    valueFromText: (text, locale) => parseInt(text) || 1
                    onValueModified: page.setNotifyAfter(value)
                }
                NumberPresets {
                    objectName: "notifyAfterPresets"
                    visible: notifyWhenDone.checked
                    values: [[30, i18n("30 seconds")], [60, i18n("1 minute")], [300, i18n("5 minutes")]]
                    onChosen: value => page.setNotifyAfter(value)
                }
            }
        }
    }
}

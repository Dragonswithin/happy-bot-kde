/*
    SPDX-License-Identifier: MIT
*/

import QtQuick

import org.kde.plasma.configuration
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasmoid

/**
 * Pages of the settings dialog (the right-click menus' "Settings…"). Nearly all of Happy Bot's settings
 * belong to the app (the widget run on its own by happy-bot-app, which
 * reports the "application" form factor), so which pages show depends on
 * the copy:
 *
 * - The app: Setup (ConfigSetup.qml: which features are set up, each opening
 *   the setup wizard on its step, and the setup check), Chat Models
 *   (model order, handoff, discovery and connections), Sounds, Appearance
 *   (ConfigAppearance.qml: the mascot, the floating Happy Bot,
 *   the popup's size, and the panel widget's icon or search bar and its
 *   width), and the pages for the app's other preferences that the daemon
 *   stores (src/happy_bot/settings.py, each loaded and saved at once through
 *   DaemonSettings.qml): behaviour, history and folders, routines, advanced.
 * - The panel widget: only Panel (ConfigPanel.qml), which says that all of
 *   Happy Bot's settings are in the app and opens them. Plasma shows it only
 *   from its panel edit mode; the widget's own menu opens the app's.
 *
 * The first page is the one the dialog opens on, even when hidden, so it is
 * a single entry that is Setup in the app and Panel in the panel.
 */
ConfigModel {
    id: pages

    readonly property bool app: Plasmoid.formFactor === PlasmaCore.Types.Application

    ConfigCategory {
        name: pages.app ? i18n("Setup") : i18n("Panel")
        icon: pages.app ? "tools-wizard" : "panel"
        source: pages.app ? "ConfigSetup.qml" : "ConfigPanel.qml"
    }
    ConfigCategory {
        name: i18n("Chat Models")
        icon: "view-list-details"
        source: "ConfigChatModels.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Sounds")
        icon: "preferences-desktop-sound"
        source: "ConfigSounds.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Notifications")
        icon: "preferences-desktop-notification"
        source: "ConfigNotifications.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Appearance")
        icon: "preferences-desktop-theme"
        source: "ConfigAppearance.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Keyboard Shortcuts")
        icon: "preferences-desktop-keyboard"
        source: "ConfigKeyboardShortcuts.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Behaviour")
        icon: "preferences-system"
        source: "ConfigBehavior.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("History & Folders")
        icon: "folder-open-recent"
        source: "ConfigHistory.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Routines & Reminders")
        icon: "chronometer"
        source: "ConfigRoutines.qml"
        visible: pages.app
    }
    ConfigCategory {
        name: i18n("Advanced")
        icon: "configure"
        source: "ConfigAdvanced.qml"
        visible: pages.app
    }
}

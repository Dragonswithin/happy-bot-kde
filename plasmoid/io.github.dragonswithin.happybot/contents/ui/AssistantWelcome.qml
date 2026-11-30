/*
    SPDX-License-Identifier: MIT
*/

pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PlasmaComponents3

/**
 * The welcome shown in a conversation that has nothing in it yet
 * (ResultsView.qml shows it while the conversation is open and empty): a
 * greeting with Happy Bot's picture (`assistantIcon`, tinted with `accent`),
 * a line on what it can do, and a few starting points (find a file, search
 * the web, desktop help, and System info, Tasks or Make a picture when switched on), which the user
 * picks and orders in the settings (`buttons`, the `ui.start_screen`
 * setting); they stay square, in one row of three, or of four once there
 * are four or more. "Find a file" emits `findFilesChosen` and "Search the
 * web" `webSearchChosen`, which ResultsView.qml turns into its finders
 * (`AssistantSession.finder`: matching applications, settings and files, or
 * bookmarks, visited websites and web pages, show as the user types);
 * "System info" emits `systemInfoChosen`, which opens SystemInfoView.qml, and
 * "Make a picture" `picturesChosen`, which opens MakePicture.qml.
 * The Help tile opens a screenshot preview and question field. It names the
 * current application when known, or offers Desktop help.
 *
 * With `firstRun` it is instead the setup wizard's first step: a welcome, the
 * theme choice (RobotPicker.qml, reported as `themeChosen`) and "Start
 * setup" (`setupChosen`), without the starting points. `revisitingSetup`
 * (the wizard reopened from the right-click menus or Settings) adds Back,
 * which emits `setupLeft`.
 */
ColumnLayout {
    id: welcome
    objectName: "assistantWelcome"

    required property string assistantIcon
    property string robotStyle: "pip"
    property bool nativeLook: false
    required property color accent
    property bool animateGreeting: false
    // The application Happy Bot was opened from ({app, class, title}), or null.
    property var helpWith: null
    property string helpWithIcon: ""
    readonly property string appName: helpWith && helpWith.app ? helpWith.app : ""
    property bool locatingApplication: false
    property bool needsModel: false
    property bool setupAvailable: false
    property bool revisitingSetup: false
    property bool firstRun: false
    property bool savingTheme: false
    property string themeError: ""
    signal themeChosen(var changes)
    signal setupChosen()
    signal setupLeft()  // Back on a reopened wizard's theme step (`revisitingSetup`)
    signal helpChosen()
    signal findFilesChosen()
    signal webSearchChosen()
    signal systemInfoChosen()
    signal tasksChosen()
    signal picturesChosen()

    // The start screen's buttons, in the user's order (`ui.start_screen`, src/happy_bot/ui_settings.py).
    property var buttons: ["files", "web", "help"]
    readonly property var tiles: welcome.buttons.map(id => {
        switch (id) {
        case "files": return { label: i18n("Find a file"), icon: "folder-open-symbolic" };
        case "web": return { label: i18n("Search the web"), icon: "globe", web: true };
        case "tasks": return { label: i18n("Tasks"), icon: "view-task", tasks: true };
        case "pictures": return { label: i18n("Make a picture"), icon: "draw-brush", pictures: true };
        case "system": return { label: i18n("System info"), icon: "speedometer", system: true };
        case "help": return welcome.appName
            ? { label: i18n("Help with %1", welcome.appName), icon: welcome.helpWithIcon || welcome.helpWith["class"],
                appIcon: true, help: true }
            : { label: i18n("Desktop help"), icon: "computer-symbolic", help: true };
        default: return null;
        }
    }).filter(tile => tile !== null)
    spacing: Kirigami.Units.largeSpacing

    Item {
        id: greeting

        readonly property real artworkWidth: Math.min(width * 0.32, Kirigami.Units.gridUnit * 8)
        Layout.fillWidth: true
        readonly property int margin: welcome.firstRun ? Kirigami.Units.largeSpacing * 2 : 0
        implicitHeight: welcome.firstRun
            ? Math.max(Kirigami.Units.gridUnit * 6, intro.implicitHeight + 2 * margin)
            : Math.max(Kirigami.Units.gridUnit * 4.75, intro.implicitHeight)

        PopupControlBackground {
            anchors.fill: parent
            visible: welcome.firstRun
            accent: welcome.accent
            nativeLook: welcome.nativeLook
        }

        ColumnLayout {
            id: intro
            anchors.left: parent.left
            anchors.leftMargin: greeting.margin
            anchors.verticalCenter: parent.verticalCenter
            width: Math.max(1, greeting.width - greeting.artworkWidth - greeting.margin * 2 - Kirigami.Units.largeSpacing)
            spacing: welcome.firstRun ? Kirigami.Units.largeSpacing : Kirigami.Units.smallSpacing

            PlasmaComponents3.Label {
                Layout.fillWidth: true
                text: welcome.firstRun ? i18n("Welcome to Happy Bot") : i18n("How can I help?")
                font.pointSize: Kirigami.Theme.defaultFont.pointSize * 1.65
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }

            PlasmaComponents3.Label {
                Layout.fillWidth: true
                visible: welcome.firstRun || !welcome.needsModel
                text: welcome.firstRun
                    ? i18n("Choose a theme for Happy Bot’s look and sounds.")
                    : i18n("Find files, explore the web, or get things done on your desktop.")
                opacity: 0.8
                wrapMode: Text.Wrap
            }
        }

        Item {
            anchors.right: parent.right
            anchors.rightMargin: greeting.margin
            anchors.verticalCenter: parent.verticalCenter
            width: greeting.artworkWidth
            height: Math.min(parent.height, width)
            Accessible.ignored: true

            GreetingPortrait {
                anchors.centerIn: parent
                width: Math.min(parent.height, parent.width * 0.85)
                height: width
                iconSource: welcome.assistantIcon
                robotStyle: welcome.robotStyle
                accent: welcome.accent
                animate: welcome.animateGreeting
            }
        }
    }

    Loader {
        Layout.fillWidth: true
        active: welcome.firstRun
        visible: active
        sourceComponent: RobotPicker {
            enabled: welcome.setupAvailable && !welcome.savingTheme
            useRobotMascot: !welcome.nativeLook
            robotStyle: welcome.robotStyle
            showSoundOption: false
            onChoiceRequested: changes => welcome.themeChosen(changes)
        }
    }
    Kirigami.InlineMessage {
        Layout.fillWidth: true
        visible: welcome.firstRun && welcome.themeError !== ""
        type: Kirigami.MessageType.Error
        text: welcome.themeError
    }
    RowLayout {
        visible: welcome.firstRun
        SetupButton {
            objectName: "leaveSetupWelcome"
            visible: welcome.revisitingSetup
            enabled: !welcome.savingTheme
            text: i18n("Back")
            icon.name: "go-previous"
            onClicked: welcome.setupLeft()
        }
        SetupButton {
            objectName: "startFirstRunSetup"
            enabled: welcome.setupAvailable && !welcome.savingTheme
            primary: true
            text: i18n("Start setup")
            icon.name: "go-next"
            onClicked: welcome.setupChosen()
        }
    }

    GridLayout {
        id: shortcuts
        objectName: "welcomeShortcuts"
        // The first-run welcome has no tiles; an empty grid would still take room and leave the
        // welcome scrolling to blank space.
        visible: welcome.tiles.length > 0
        Layout.fillWidth: true
        // Squares in one row: three columns, four once there are four or more buttons (more wrap), so
        // fewer buttons leave room instead of stretching wide.
        columns: width >= Kirigami.Units.gridUnit * 25 ? (welcome.tiles.length > 3 ? 4 : 3) : 1
        rowSpacing: Kirigami.Units.smallSpacing
        columnSpacing: Kirigami.Units.largeSpacing
        uniformCellWidths: true

        Repeater {
            model: welcome.tiles

            PlasmaComponents3.ItemDelegate {
                id: shortcut
                required property var modelData
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 0
                padding: Kirigami.Units.largeSpacing * 1.5
                text: modelData.label
                enabled: !modelData.help || !welcome.locatingApplication
                Accessible.description: modelData.help ? (welcome.appName
                    ? i18n("Preview a screenshot of this window, then ask a question.")
                    : i18n("Preview a screenshot of your desktop, then ask a question.")) : ""
                AssistantToolTip {
                    accent: welcome.accent
                    text: shortcut.Accessible.description
                    visible: modelData.help === true && parent.hovered
                }
                onClicked: modelData.help ? welcome.helpChosen()
                    : modelData.web ? welcome.webSearchChosen()
                    : modelData.tasks ? welcome.tasksChosen()
                    : modelData.pictures ? welcome.picturesChosen()
                    : modelData.system ? welcome.systemInfoChosen()
                    : welcome.findFilesChosen()

                background: Rectangle {
                    radius: Kirigami.Units.cornerRadius * 2
                    color: Qt.alpha(shortcut.hovered || shortcut.down ? welcome.accent : Kirigami.Theme.textColor,
                                    shortcut.down ? 0.16 : shortcut.hovered ? 0.10 : 0.035)
                    border.color: shortcut.visualFocus ? welcome.accent : Qt.alpha(Kirigami.Theme.textColor, 0.14)
                }
                contentItem: GridLayout {
                    columns: shortcuts.columns === 1 ? 2 : 1
                    rowSpacing: Kirigami.Units.largeSpacing
                    columnSpacing: Kirigami.Units.largeSpacing
                    Kirigami.Icon {
                        source: shortcut.modelData.icon
                        fallback: "computer-symbolic"
                        // An application's own icon keeps its colours; the symbolic ones take the accent.
                        isMask: !shortcut.modelData.appIcon
                        color: Qt.tint(Kirigami.Theme.textColor, Qt.alpha(welcome.accent, 0.55))
                        Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                        Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                    }
                    PlasmaComponents3.Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: shortcut.text
                        wrapMode: Text.Wrap
                    }
                }
            }
        }
    }
}

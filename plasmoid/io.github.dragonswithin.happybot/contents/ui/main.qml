/*
    SPDX-License-Identifier: MIT
*/

pragma ComponentBehavior: Bound

import QtQuick
import QtCore as QtCore

import org.kde.kirigami as Kirigami
import org.kde.plasma.core as PlasmaCore
import QtQuick.Controls as QQC2
import org.kde.plasma.plasma5support as P5Support
import org.kde.plasma.plasmoid

import "barInput.js" as BarInput

/**
 * Root of the panel applet. It composes the visual parts around one
 * AssistantSession and owns the rules that connect them:
 *
 * - What the panel shows (`barMode`). By default (the `inputInPanel`
 *   setting) a search bar (PanelBar.qml) on a horizontal panel; with it off,
 *   the assistant's icon (CompactRepresentation.qml), which opens the popup.
 *   Vertical panels and the app (`standalone`) always get the icon.
 * - Icon form: the popup (ResultsPopup.qml) is where typing happens. A
 *   click on the icon, or the applet's activation shortcut, opens it with
 *   the cursor in its field; the same again, Escape on an empty field, the
 *   close button or a click anywhere else closes it. The panel itself never
 *   takes keyboard focus, so Plasma's panel focus indicator never appears.
 * - Search-bar form: the panel field is a search, like the application
 *   launcher's. As the user types, after a short pause (`searchDelay`,
 *   `session.search`), what matches on this computer shows right above the
 *   bar (PanelResults.qml, which never takes the keyboard, so typing stays
 *   in the bar): instant commands, quick answers, characters, installed
 *   applications, settings pages, saved chats, then files, with an "Ask Happy Bot about …"
 *   row below. The top result is selected (`barSelectedIndex`); Down and Up
 *   move the selection, Down past the last result reaches the Ask row.
 *   Enter opens the selected result, and Enter typed before the results
 *   arrive waits for them (`acceptAfterSearch`), so a quick "minecraft" +
 *   Enter starts the launcher rather than asking. The assistant is asked
 *   only from the Ask row (clicked, or selected with Enter, as it is when
 *   nothing matched): the popup opens with the request (`askFromBar`).
 *   Before anything is typed, focusing the bar shows what was used last as
 *   chips (`session.showRecent`: applications, files, settings, chats);
 *   nothing is selected, Down steps into them and Up from the first goes
 *   back to the field (Up there recalls earlier requests). Typing replaces
 *   them with matches. Instant commands ("volume 30", "lock") are results
 *   too; one that fails opens the popup, where the error shows.
 *   Enter on an empty bar with no chip selected, the logo or the widget
 *   shortcut opens the popup (text already typed moves into its field). The bar is cleared once a
 *   result is opened or the request asked, and when the user clicks away
 *   from the bar or from the popup it opened (`barBlur`, `onDismissed`), so
 *   it is empty for the next search.
 * - The open assistant (popup or floating) shows the file finder, current
 *   chat or welcome screen, and typing there is a request: nothing is
 *   searched as the user types and Enter sends it to the assistant, which
 *   searches when the request needs it. On the welcome screen, after a short
 *   pause (`commandDelay`, `session.matchStart`), an instant command ("timer
 *   10m", "volume 30") gets a line saying Enter runs it at once instead of
 *   asking, and a sum, conversion, date, time elsewhere or character shows its
 *   answer right away (a click copies it); Enter on one of those opens the
 *   Calculate page with the text (`openCalculate`). Matching applications show
 *   there too (a click starts one); Enter starts the first when the text is
 *   the start of its name ("firef"), opens "Search the web" with a web
 *   address ("github.com", `openWebSearch`), and otherwise asks. Only the file finder ("Find a file"
 *   on the welcome screen, `session.finding`, `searchable`) shows the
 *   same recent chips as the empty panel bar until something is typed, and
 *   searches as the user types. "Search the web" is the same finder for
 *   bookmarks, visited websites, the offline library's pages (once it
 *   is set up) and web pages, after a longer pause (the web search is
 *   slower); an offline library page opens inside Happy Bot, and the Ask row asks
 *   the assistant to search the web. "Find a file" searches applications,
 *   settings, saved chats and files; there Down/Up move a
 *   selection, Tab completes the top result's name, Enter opens the
 *   selected result, and the Ask row below asks the assistant to find it. Unlike
 *   the panel bar it leaves out answers, characters and instant commands, and
 *   it looks for photos only when the text asks for them. "Calculate" is the
 *   third finder: only answers (sums, conversions, dates, times elsewhere) and
 *   characters, Enter copies the selected one, and before anything is typed
 *   it shows the answers copied there this session. Leaving (Back,
 *   Escape on an empty field, closing, sending) ends it. Optional prefixes
 *   (barInput.js) say what Enter asks (`?` web, `>` a shell command). With
 *   no results, Up and Down recall earlier requests from this session.
 *
 * Happy Bot also runs as an app of its own (`standalone`): `happy-bot-app`
 * starts this widget in Plasma's plasmawindowed, and the "Happy Bot" entry
 * in the application menu runs it. Then the widget hides plasmawindowed's
 * window and shows only the floating Happy Bot (FloatingButton.qml) over
 * other windows; launching it again or clicking its tray entry opens the
 * floating view (the second launch arrives as `/app/wait` from the
 * daemon). In a panel there is no floating button; the panel widget and
 * the app can run side by side.
 *
 * The "Fix selected text" shortcut reaches the app as the "fix" show
 * request: it opens like the hotkey and shows the selected text with its
 * rewrite buttons (`session.startFixing`, SelectionFixCard.qml); typing
 * there gives an instruction for the text, and Replace closes Happy Bot
 * while the result is pasted in its place.
 *
 * The floating Happy Bot and the hotkey (the widget's global shortcut)
 * both call `openForApplication`, which notes the application the user is
 * in (`session.captureApplication`) so questions are about it; the panel's
 * icon, bar and logo note it as well. In the app,
 * Happy Bot opens right at the floating button, in the same view as the
 * popup; in a panel, in the bar or popup.
 * While the floating one is open it is the `surface` the keyboard handlers
 * work on (selection, Enter, putting text in the field). Opening from the
 * panel notes the application too: with the panel focused, the window the
 * user was in is the topmost one on the desktop (kwin_bridge's
 * CURRENT_WINDOW_JS), so "Help with …" works there as from the floating
 * button. The button's position is saved in
 * `floatingX`/`floatingY` when it is dragged.
 *
 * The floating button's right-click opens its own menu (settings, the setup
 * wizard, new conversation, send feedback, quit the app), without "Remove from panel",
 * which there would remove the floating button along with the widget. A press
 * held there by a finger opens Happy Bot and shows the same menu inside it
 * (`floatingTouchMenu`; a popup window needs a mouse or key press); so does
 * one held on the panel icon or the bar's logo, in the panel popup
 * (`panelTouchMenu`, `showPanelTouchMenu`). Both
 * menus' "Send feedback…" opens `feedbackUrl` (metadata.json's
 * BugReportUrl) in the browser; nothing is sent from Happy Bot itself.
 * Settings: nearly all of Happy Bot's settings belong to the app. The
 * daemon keeps them (models, tools, behaviour, history, routines, and the
 * look and feel in `session.ui`), so the panel widget follows the app.
 * In the panel, "Settings…" (and every "open settings" in the
 * popup) opens the app's settings, starting the app if needed
 * (`openAppSettings`). That is Happy Bot's one settings dialog: even this
 * widget's icon-or-search-bar and bar width are set there (Appearance,
 * through the daemon's `/panel`); the widget's own Plasma page, reached only
 * from Plasma's panel edit mode, points there (contents/config/config.qml).
 *
 * A right-click on the icon or the bar opens the applet's own small menu
 * (settings, the setup wizard, tasks, new conversation, send feedback,
 * remove). "Setup wizard…" (`openSetup`) opens Happy Bot on the wizard's
 * first step; Settings and `happy-bot app setup` reach it in the app as the
 * "setup" show request.
 *
 * The daemon's address and token belong to DaemonClient.qml. The settings
 * dialog (contents/config/config.qml) holds appearance options and the
 * assistant's own setup; `openSettings` shows it, which is where a "no model
 * yet" message sends the user. ChatViewReporter.qml tells the daemon which chat
 * is on screen, so a long request finishing there plays its sound without a
 * notification over the answer.
 */
PlasmoidItem {
    id: root

    readonly property bool barMode: Plasmoid.configuration.inputInPanel
        && Plasmoid.formFactor !== PlasmaCore.Types.Vertical && !standalone
    property bool wantsInput: false
    property string pendingQuery: ""
    // Enter pressed while the search for this text was still running: acted on when it finishes.
    property string acceptAfterSearch: ""
    property bool acceptFromBar: false  // that Enter came from the panel bar (`barAccepted`)
    property string talkSource: ""  // where listening started: "bar" or "assistant" (`talk`)
    // The panel bar's results (PanelResults.qml): the selected one, and whether the bar has the
    // keyboard (kept a moment after it loses it, so a click on a result still lands).
    property int barSelectedIndex: -1
    property bool barFocused: false
    readonly property string barText: root.barMode && root.fullRepresentationItem
        ? String(root.fullRepresentationItem.text || "").trim() : ""
    // Requests sent from the bar in this session, oldest first, for Up/Down
    // recall; `recallIndex` is the one shown (equal to the length: none).
    property var sentRequests: []
    property int recallIndex: 0

    readonly property bool animatePanelMascot: !standalone && session.ui.robot_mascot && session.ui.mascot_animations !== false
    readonly property string robotStyle: session.ui.robot_style ?? "pip"
    readonly property var controlAppearance: session.ui
    readonly property color assistantAccent: Look.assistantAccent(session.ui.robot_mascot, robotStyle, Kirigami.Theme.highlightColor)

    // plasmawindowed publishes this string as the tray's theme icon name.
    Plasmoid.icon: {
        if (session.ui.robot_mascot && (root.standalone || iconActivity.trayPose)) {
            return Look.robotThemeIcon(Plasmoid.pluginName, root.robotStyle, iconActivity.trayPose);
        }
        if (iconActivity.recording) {
            return Plasmoid.pluginName + "-microphone-active";
        }
        return Look.assistantIcon(session.ui.robot_mascot, root.robotStyle);
    }
    // plasmawindowed passes only the title to the tray icon's tooltip, so the app names a nudge there
    // ("Happy Bot: Software updates are available"); in a panel the tooltip's own second line says it.
    // Plasma names the Settings window from the title when it opens it, so `openSettings` asks for the
    // plain one meanwhile (`plainTitle`), keeping "Happy Bot Settings".
    Plasmoid.title: standalone && !plainTitle && iconActivity.description()
        ? i18n("Happy Bot: %1", iconActivity.description()) : i18n("Happy Bot")
    property bool plainTitle: false
    Timer {
        id: plainTitleTimer
        interval: 1000
        onTriggered: root.plainTitle = false
    }
    Plasmoid.status: {
        if (wantsInput) {
            return PlasmaCore.Types.AcceptingInputStatus;
        }
        if (session.pendingApprovals > 0) {
            return PlasmaCore.Types.NeedsAttentionStatus;
        }
        return iconActivity.recording || session.busy || popup.visible || root.floatingOpen ? PlasmaCore.Types.ActiveStatus : PlasmaCore.Types.PassiveStatus;
    }
    toolTipSubText: iconActivity.description() || session.statusText
    activationTogglesExpanded: false
    preferredRepresentation: barMode ? fullRepresentation : compactRepresentation

    onBarModeChanged: {
        root.wantsInput = false;
        root.closePopup();
    }

    // Run as the Happy Bot app (happy-bot-app: plasmawindowed, which gives the "application" form
    // factor) rather than in a panel or on the desktop: then this is the floating Happy Bot only.
    readonly property bool standalone: Plasmoid.formFactor === PlasmaCore.Types.Application
    // Where "Send feedback…" goes: metadata.json's BugReportUrl, which Plasma's About page also shows.
    readonly property string feedbackUrl: Plasmoid.metaData.bugReportUrl || ""
    // The app's host window (plasmawindowed's), hidden: the floating Happy Bot is the app's face.
    readonly property var hostWindow: standalone ? root.Window.window : null
    property bool hostWindowSeen: false
    // "Show yourself" requests seen from the daemon (`happy-bot app show`); -1 before the first answer.
    property int showRequests: -1
    property int panelPresses: -1

    // The floating Happy Bot in the app, and whether it is open. While it is open it is
    // where the user types, so the keyboard handlers below work on it instead of the panel popup.
    readonly property var floating: floatingLoader.item
    readonly property bool floatingOpen: floating !== null && floating.expanded
    readonly property var surface: floatingOpen ? floating : popup

    IconActivity {
        id: iconActivity
        nudgesEnabled: session.ui.mascot_nudges !== false
    }

    readonly property bool assistantOpen: popup.visible || floatingOpen
    property bool openingForVoice: false
    onAssistantOpenChanged: {
        if (assistantOpen && !openingForVoice && !session.listening) {
            session.request("POST", "/sound/play", { event: "open" }, () => {}, () => {});
        }
    }

    // A capture can be shorter than the normal status refresh. Both applet
    // instances wait independently, including while an assistant request runs.
    Timer {
        id: activityWait
        property string revision: ""
        interval: 0
        running: true
        onTriggered: session.request("GET", "/icon/activity?seen=" + revision, null, data => {
            iconActivity.apply(data);
            if (session.applyHistoryClears(data)) root.refreshAfterHistoryClear();
            revision = data.revision;
            interval = 0;
            restart();
        }, () => {
            iconActivity.apply({});
            revision = "";
            interval = 5000;
            restart();
        })
    }

    AssistantSession {
        id: session
        nudges: iconActivity.nudgesEnabled ? iconActivity.nudges : []
        configuredUrl: Plasmoid.configuration.daemonUrl || ""
        onSearchClearRevisionChanged: {
            root.sentRequests = root.sentRequests.filter(item => item.sent > session.searchClearRevision);
            root.recallIndex = root.sentRequests.length;
        }
        // A reset cancels Enter before the old search can finish in onSearchingChanged.
        onSearchReset: {
            root.acceptAfterSearch = "";
            root.acceptFromBar = false;
        }
        // The top result starts selected, so Enter opens it; with none, the Ask row is selected (-1).
        // The empty bar's suggestions start with nothing selected, so Enter there still opens the popup.
        onHitsChanged: {
            popup.selectedIndex = session.hits.length > 0 && !session.showingRecent ? 0 : -1;
            root.barSelectedIndex = popup.selectedIndex;
            if (root.floating) {
                root.floating.selectedIndex = popup.selectedIndex;
            }
        }
        onSearchingChanged: {
            if (!session.searching && root.acceptAfterSearch.length > 0) {
                const text = root.acceptAfterSearch;
                const fromBar = root.acceptFromBar;
                root.acceptAfterSearch = "";
                root.acceptFromBar = false;
                if (fromBar) {
                    root.barAccepted(text);
                } else {
                    root.handleAccepted(text);
                }
            }
        }
        // A "Help with …" screenshot briefly made the application active; take the keyboard back.
        onCapturingChanged: {
            if (!capturing && session.helpDraft) {
                root.surface.refocus();
            }
        }
    }

    // No "finished" notification over a chat being read (ChatViewReporter.qml).
    ChatViewReporter {
        session: session
        client: root.standalone ? "app" : "panel"
        open: root.assistantOpen
    }

    Timer {
        id: commandDelay
        interval: 200  // ms of no typing on the start screen before looking the text up (`session.matchStart`)
        onTriggered: session.matchStart(root.pendingQuery)
    }

    Timer {
        id: searchDelay
        // ms of no typing before searching: the web finder's searches take a second, so it waits longer
        interval: session.finder === "web" ? 600 : 200
        onTriggered: session.search(root.pendingQuery)
    }

    // Plasma panels can receive a click while the assistant keeps keyboard focus.
    PanelPressObserver {
        parent: !root.standalone && (Plasmoid.formFactor === PlasmaCore.Types.Horizontal
                                    || Plasmoid.formFactor === PlasmaCore.Types.Vertical)
            ? root.Window.window?.contentItem ?? null : null
        enabled: parent !== null
        applet: root.barMode ? root.fullRepresentationItem : root.compactRepresentationItem
        onOutsidePressed: {
            const hiddenAt = popup.hiddenAt;
            const dismiss = popup.visible;
            // Let Plasma finish delivering the press before changing the layer surface.
            Qt.callLater(() => {
                if (dismiss && popup.visible && popup.hiddenAt === hiddenAt && !popup.holdOpen)
                    popup.visible = false;
                session.request("POST", "/app/panel-press", {}, () => {}, () => {});
            });
        }
    }

    ResultsPopup {
        id: popup
        useRobotMascot: session.ui.robot_mascot
        session: session
        widthInGridUnits: session.ui.popup_width
        heightInGridUnits: session.ui.popup_height
        anchorItem: root
        location: Plasmoid.location
        onQueryEdited: text => root.handleEdited(text)
        onAccepted: text => root.handleAccepted(text)
        onAskRequested: text => root.askAssistant(text)
        onTalkRequested: root.talk("assistant")
        onSelectionMove: delta => root.moveSelection(delta)
        onCompleteRequested: root.completeFromTop()
        onHitActivated: location => root.openLocation(location)
        onResultActivated: hit => root.openHit(hit)
        onFileActionRequested: (hit, action) => root.fileAction(hit, action)
        onCloseRequested: root.closePopup()
        onSettingsRequested: root.openSettings()
        onDismissed: root.popupHidden()
    }

    compactRepresentation: CompactRepresentation {
        id: compactIcon
        accent: root.assistantAccent
        status: session.status
        iconName: Plasmoid.icon
        activity: iconActivity
        robotStyle: root.robotStyle
        animateMascot: root.animatePanelMascot
        busy: session.busy
        needsAttention: session.pendingApprovals > 0
        Accessible.description: iconActivity.description()
        open: popup.visible
        onClicked: {
            session.captureApplication();  // the application the user was in, as from the floating button
            popup.fingerInput = compactIcon.pressedByFinger;  // a finger: no on-screen keyboard until the field is tapped
            root.togglePopup();
        }
        onMenuRequested: compactIcon.pressedByFinger ? root.showPanelTouchMenu() : contextMenu.popup(compactIcon)
    }

    // The floating Happy Bot over other windows (FloatingButton.qml): the app's whole interface.
    // It opens into the same view as the popup, right where it is; no panel is needed.
    Loader {
        id: floatingLoader
        active: root.standalone
        sourceComponent: FloatingButton {
            id: floatingButton
            session: session
            posX: session.ui.floating_x
            posY: session.ui.floating_y
            popupPosition: Qt.point(session.ui.floating_popup_x ?? -1, session.ui.floating_popup_y ?? -1)
            onPopupMoved: (x, y) => session.saveUi({ floating_popup_x: x, floating_popup_y: y })
            idleOpacity: session.ui.floating_opacity / 100
            activity: iconActivity
            busy: session.busy
            useRobotMascot: session.ui.robot_mascot
            menuOpen: floatingMenu.visible || floatingTouchMenu.visible
            widthInGridUnits: session.ui.popup_width
            heightInGridUnits: session.ui.popup_height
            onClicked: root.openForApplication()
            // A held finger's menu opens inside Happy Bot's window (HappyBotMenu.qml `ownWindow`): open it first.
            onMenuRequested: {
                if (floatingButton.menuByFinger) {
                    root.openForApplication();
                    floatingTouchMenuDelay.restart();
                } else {
                    floatingMenu.popup(floatingButton.contentItem);
                }
            }
            onMoved: (x, y) => session.saveUi({ floating_x: x, floating_y: y })
            onQueryEdited: text => root.handleEdited(text)
            onAccepted: text => root.handleAccepted(text)
            onAskRequested: text => root.askAssistant(text)
            onTalkRequested: root.talk("assistant")
            onSelectionMove: delta => root.moveSelection(delta)
            onCompleteRequested: root.completeFromTop()
            onHitActivated: location => root.openLocation(location)
            onResultActivated: hit => root.openHit(hit)
            onFileActionRequested: (hit, action) => root.fileAction(hit, action)
            onCloseRequested: root.closePopup()
            onSettingsRequested: root.openSettings()
            onDismissed: root.popupHidden()
        }
    }

    // The search-bar form, shown inline in the panel when `barMode`. The
    // applet never expands into it as a popup (`activationTogglesExpanded`
    // is false), so in the icon form it is unused.
    fullRepresentation: PanelBar {
        id: panelBar
        nativeLook: !session.ui.robot_mascot
        accent: root.assistantAccent
        robotStyle: root.robotStyle
        iconDescription: iconActivity.description()
        busy: session.busy
        statusText: session.pendingApprovals > 0 ? i18n("Waiting for your approval — open Happy Bot")
            : session.needsSetup && session.status !== "offline" ? i18n("Type here, or press Enter to set up")
            : session.statusText
        offline: session.status === "offline" || session.pendingApprovals > 0 || session.needsSetup
        iconName: Plasmoid.icon
        activity: iconActivity
        animateMascot: root.animatePanelMascot
        widthInGridUnits: Plasmoid.configuration.barWidth

        onFocusRequested: {
            session.captureApplication();
            if (session.pendingApprovals > 0) {
                root.openPopup();
            } else {
                root.focusBar();
            }
        }
        voiceEnabled: session.voiceEnabled
        listening: session.listening
        voiceProblem: session.voiceProblem
        onMicClicked: root.talk("bar")
        onAccepted: text => root.barAccepted(text)
        onTextEdited: text => root.barEdited(text)
        onSelectionMove: delta => root.moveBarSelection(delta)
        onDismissed: root.closePopup()
        onMenuRequested: panelBar.menuByFinger ? root.showPanelTouchMenu() : contextMenu.popup(panelBar)
        onIconClicked: {
            session.captureApplication();
            root.togglePopup();
        }
        onInputFocusedChanged: {
            if (inputFocused) {
                barBlur.stop();
                root.barFocused = true;
                if (root.barText.length === 0 && !session.showingRecent) {
                    session.showRecent();
                }
            } else {
                root.wantsInput = false;
                barBlur.restart();
            }
        }
    }

    Timer {
        id: barBlur
        interval: 300  // ms: a click on a result arrives after the bar has let go of the keyboard
        onTriggered: {
            root.barFocused = false;
            // Clicked away from the bar: the search is over, so the bar starts empty next time.
            if (!popup.visible && root.barMode && root.fullRepresentationItem && !session.listening) {
                root.fullRepresentationItem.setText("");
                searchDelay.stop();
                root.acceptAfterSearch = "";
                session.clearSearch();
            }
        }
    }

    // What matches the panel bar's text, right above the bar while the user types there.
    PanelResults {
        session: session
        visualParent: root.fullRepresentationItem
        location: Plasmoid.location
        visible: root.barMode && root.barFocused && !popup.visible
            && (root.barText.length > 0 ? session.searching || session.searchedText.length > 0
                                        : session.showingRecent && session.hits.length > 0)
        minimumWidthInGridUnits: session.ui.popup_width
        maximumHeightInGridUnits: session.ui.popup_height
        query: root.barText
        selectedIndex: root.barSelectedIndex
        assistantIcon: Look.assistantIcon(session.ui.robot_mascot, root.robotStyle)
        useRobotMascot: session.ui.robot_mascot
        onResultActivated: hit => root.openBarHit(hit)
        onFileActionRequested: (hit, action) => {
            if (action === "ask") {
                session.clearSearch();
            }
            root.fileAction(hit, action);
        }
        onAskRequested: text => root.askFromBar(text)
    }

    // Plasma exports these actions to the system tray when running standalone.
    // The shortcut menus use the same actions so labels and behavior stay in sync.
    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            id: configureHappyBot
            // "Settings…", not "Configure…": setting features up is the wizard's job (the next action);
            // Settings holds the app's preferences.
            text: i18n("Settings…")
            icon.name: "configure"
            onTriggered: root.openSettings()
        },
        PlasmaCore.Action {
            id: setupWizard
            text: i18n("Setup wizard…")
            icon.name: "tools-wizard"
            onTriggered: root.openSetup()
        },
        PlasmaCore.Action {
            id: newConversation
            text: i18n("New conversation")
            icon.name: "document-new"
            onTriggered: {
                session.stopFinding();
                session.newChat();
                root.clearInput();
                root.openForApplication();
            }
        },
        PlasmaCore.Action {
            id: sendFeedback
            text: i18n("Send feedback…")
            icon.name: "tools-report-bug"
            visible: root.feedbackUrl.length > 0
            onTriggered: root.openLocation(root.feedbackUrl)
        }
    ]

    // The right-click menus (HappyBotMenu.qml): the panel icon's and bar's, and the floating button's,
    // which has no "Remove from panel" (it is not in a panel) and whose Quit ends the app.
    HappyBotMenu {
        id: contextMenu
        nativeLook: !session.ui.robot_mascot
        accent: root.assistantAccent
        configureAction: configureHappyBot
        wizardAction: setupWizard
        newChatAction: newConversation
        feedbackAction: sendFeedback
        onTasksRequested: root.openTasks()
        onRemoveRequested: Plasmoid.internalAction("remove").trigger()
    }
    HappyBotMenu {
        id: floatingMenu
        standalone: true
        nativeLook: !session.ui.robot_mascot
        accent: root.assistantAccent
        configureAction: configureHappyBot
        wizardAction: setupWizard
        newChatAction: newConversation
        feedbackAction: sendFeedback
        onTasksRequested: root.openTasks()
        onQuitRequested: root.quitStandalone()
    }
    // The same menu for a finger, inside the open floating window (a popup window needs a mouse or key press).
    HappyBotMenu {
        id: floatingTouchMenu
        objectName: "floatingTouchMenu"
        ownWindow: false
        parent: root.floating ? root.floating.contentItem : null
        standalone: true
        nativeLook: !session.ui.robot_mascot
        accent: root.assistantAccent
        configureAction: configureHappyBot
        wizardAction: setupWizard
        newChatAction: newConversation
        feedbackAction: sendFeedback
        onTasksRequested: root.openTasks()
        onQuitRequested: root.quitStandalone()
    }
    // The panel's menu for a finger, inside the open popup (a popup window needs a mouse or key press).
    HappyBotMenu {
        id: panelTouchMenu
        objectName: "panelTouchMenu"
        ownWindow: false
        parent: popup.contentItem
        nativeLook: !session.ui.robot_mascot
        accent: root.assistantAccent
        configureAction: configureHappyBot
        wizardAction: setupWizard
        newChatAction: newConversation
        feedbackAction: sendFeedback
        onTasksRequested: root.openTasks()
        onRemoveRequested: Plasmoid.internalAction("remove").trigger()
    }
    function showPanelTouchMenu() {
        popup.fingerInput = true;
        root.openPopup();
        panelTouchMenuDelay.restart();
    }
    Timer {
        id: panelTouchMenuDelay
        interval: Kirigami.Units.longDuration + 100  // the popup has opened
        onTriggered: {
            const host = panelTouchMenu.parent;
            if (host)
                panelTouchMenu.popup(host, Math.max(0, (host.width - panelTouchMenu.implicitWidth) / 2),
                                     Kirigami.Units.gridUnit * 3);
        }
    }
    Timer {
        id: floatingTouchMenuDelay
        interval: Kirigami.Units.longDuration + 100  // the window has grown open
        onTriggered: {
            const host = floatingTouchMenu.parent;
            if (host)
                floatingTouchMenu.popup(host, Math.max(0, (host.width - floatingTouchMenu.implicitWidth) / 2),
                                        Kirigami.Units.gridUnit * 3);
        }
    }

    function openTasks() {
        if (root.standalone) root.openForApplication();
        else root.openPopup();
        session.showTasks();
        root.clearInput();
    }

    P5Support.DataSource {
        id: appExit
        engine: "executable"
        connectedSources: []
        onNewData: (source, data) => {
            disconnectSource(source);
            if (data["exit code"] !== 0)
                root.reportQuitFailure();
        }
    }

    function reportQuitFailure() {
        root.openForApplication();
        session.appendEntry("error", i18n("Could not quit Happy Bot."));
    }

    function quitStandalone() {
        // plasmawindowed keeps its event loop running after QML's quit
        // signal. The launcher can stop the standalone app without the daemon.
        const paths = QtCore.StandardPaths;
        const launcher = String(paths.findExecutable("happy-bot-app"))
            || String(paths.findExecutable("happy-bot-app", [Look.homePath + "/.local/bin"]));
        if (!launcher) {
            root.reportQuitFailure();
            return;
        }
        const path = decodeURIComponent(launcher.replace(/^file:\/\//, ""));
        appExit.connectSource("'" + path.replace(/'/g, "'\\''") + "' --quit");
    }

    // The app: hide the host window when it appears; when it appears again (its tray entry was
    // clicked), hide it and open the floating Happy Bot instead.
    Connections {
        target: root.hostWindow
        function onVisibleChanged() {
            if (!root.hostWindow.visible) {
                return;
            }
            const reopen = root.hostWindowSeen;
            root.hostWindowSeen = true;
            root.hostWindow.hide();
            if (reopen) Qt.callLater(root.openForApplication);
        }
    }

    onHostWindowChanged: {
        if (root.hostWindow) {
            root.hostWindow.flags = Qt.Tool | Qt.FramelessWindowHint;
            root.hostWindow.color = "transparent";
        }
        if (root.hostWindow && root.hostWindow.visible) {
            root.hostWindowSeen = true;
            Qt.callLater(function() { root.hostWindow.visible = false; });
        }
    }

    /** The app waits for "show yourself" (a second launch, or the hotkey) through the daemon. */
    function waitForShowRequest() {
        session.request("GET", "/app/wait?seen=" + root.showRequests + "&panel_seen=" + root.panelPresses,
                        null, function(data) {
            if (root.panelPresses >= 0 && data.panel_presses > root.panelPresses
                    && root.floatingOpen && !root.floating.holdOpen)
                root.floating.close();
            root.panelPresses = data.panel_presses ?? -1;
            // A second launch or the launch shortcut opens the floating Happy Bot, or closes it when open;
            // the panel widget asks for the settings. A request that started the app counts too.
            const fresh = root.showRequests >= 0 ? data.count > root.showRequests
                                                 : data.age >= 0 && data.age < 30;
            if (fresh && data.action === "settings") {
                root.openSettings();
            } else if (fresh && (data.action === "setup" || data.action.startsWith("setup:"))) {
                root.openSetup(data.action.replace(/^setup:?/, ""));
            } else if (fresh && data.action === "fix") {
                // The "Fix selected text" shortcut: the daemon noted the selection; show it with its buttons.
                root.openForApplication();
                session.startFixing();
            } else if (fresh && data.action === "talk") {
                // The "Talk to Happy Bot" shortcut: open here, listening (pressed again: stop and send).
                if (!session.listening) {
                    root.openingForVoice = true;
                    root.openForApplication();
                    root.openingForVoice = false;
                }
                root.talk("assistant");
            } else if (fresh && data.action.startsWith("chat:")) {
                // The "finished" notification's Open: show that conversation, opening Happy Bot if needed.
                if (!root.floatingOpen) root.openForApplication();
                root.surface.resumeChat(data.action.substring(5));
            } else if (fresh && data.action === "open") {
                if (root.floatingOpen) {
                    root.closePopup();
                } else {
                    root.openForApplication();
                }
            }
            root.showRequests = data.count;
            root.waitForShowRequest();
        }, function(data) {
            showRetry.start();
        });
    }

    Timer {
        id: showRetry
        interval: 5000
        onTriggered: root.waitForShowRequest()
    }

    Component.onCompleted: {
        if (root.standalone) {
            root.waitForShowRequest();
        }
    }

    /** The panel widget: Happy Bot's settings belong to the app, so start it if needed and open them there. */
    function openAppSettings() {
        root.closePopup();
        session.request("POST", "/app", { start: true }, function(data) {
            session.request("POST", "/app/show", { action: "settings" }, function(data) {}, function(data) {});
        }, function(data) {});
    }

    // Before the look-and-feel settings moved to the daemon, each copy kept its own in Plasma. Each
    // copy hands over the values it had changed, once ("imported"), so nothing set earlier is lost.
    Connections {
        target: session
        function onUiLoadedChanged() {
            const copy = root.standalone ? "app" : "panel";
            const ui = session.ui;
            if (!session.uiLoaded || (ui.imported || []).indexOf(copy) >= 0) {
                return;
            }
            const config = Plasmoid.configuration;
            const old = {
                robot_mascot: [config.useRobotMascot, false], popup_width: [config.popupWidth, 30],
                popup_height: [config.popupHeight, 26], floating_opacity: [config.floatingOpacity, 40],
                floating_x: [config.floatingX, -1], floating_y: [config.floatingY, -1]
            };
            const changes = { imported: (ui.imported || []).concat([copy]) };
            for (const key in old) {
                if (old[key][0] !== undefined && old[key][0] !== old[key][1]) {
                    changes[key] = old[key][0];
                }
            }
            session.saveUi(changes);
        }
    }

    /** "Setup wizard…": open Happy Bot where the user is (the floating Happy Bot or popup in the app, the
     *  panel's popup in a panel) showing the setup wizard's first step, or `step` (Settings' Setup page:
     *  "chat", "voice", "speech", "files", "web" or "library"; ResultsView.qml `openSetup`). */
    function openSetup(step = "") {
        if (root.standalone) root.openForApplication();
        else root.openPopup();
        (root.floatingOpen ? root.floating : popup).openSetup(step);
    }

    function openSettings() {
        if (!root.standalone) {
            root.openAppSettings();
            return;
        }
        root.closePopup();
        root.plainTitle = true;
        Plasmoid.internalAction("configure").trigger();
        plainTitleTimer.restart();
    }

    function popupHidden() {
        root.acceptAfterSearch = "";
        if (!session.finding) searchDelay.stop();
        root.cancelTalking();
    }

    function openPopup() {
        browserHandoff.stop();
        if (popup.visible) {
            return;
        }
        popup.prepareOpen();
        const bar = root.barMode ? root.fullRepresentationItem : null;
        if (bar) {
            const draft = bar.text;
            bar.releaseFocus();
            root.wantsInput = false;
            root.barFocused = false;
            barBlur.stop();
            searchDelay.stop();
            root.acceptAfterSearch = "";
            if (!draft.trim() && !session.finding && session.showingRecent) session.clearSearch();
            if (draft.trim()) {
                popup.parkChat();
                session.startFinding("files");
                bar.setText("");
                popup.setInput(draft);
            }
        }
        session.refreshHistory();
        session.refreshStatus();  // picks up AIs added in the settings since the last check
        popup.visible = true;
    }

    function closePopup() {
        browserHandoff.stop();
        if (root.floatingOpen) {
            root.floating.closingPopup();
            root.floating.close();
        } else if (popup.visible || Date.now() - popup.hiddenAt < 300) {
            popup.closingPopup();
        } else if (root.barMode && root.fullRepresentationItem) {
            root.fullRepresentationItem.setText("");
        }
        popup.visible = false;
    }

    function focusBar() {
        if (popup.visible)
            root.closePopup();
        root.wantsInput = true;
        // The panel window gains focus only after the status change above is
        // processed, so the bar is focused on the next event loop turn.
        Qt.callLater(function() {
            if (root.wantsInput && !popup.visible && root.barMode && root.fullRepresentationItem) {
                root.fullRepresentationItem.takeFocus();
            }
        });
    }

    /** Puts text in whichever field the user types in: the floating Happy Bot, the panel bar or the popup. */
    function setInput(text) {
        if (root.floatingOpen) {
            root.floating.setInput(text);
        } else if (!popup.visible && root.barMode && root.fullRepresentationItem) {
            root.fullRepresentationItem.setText(text);
        } else {
            popup.setInput(text);
        }
    }

    function clearInput() {
        root.setInput("");
    }

    /** The floating button and the hotkey: open Happy Bot noting the application the user is in.
     *  With the floating button on, it opens right there; otherwise in the panel bar or popup. */
    function openForApplication() {
        browserHandoff.stop();
        session.captureApplication();
        if (root.floating) {
            popup.visible = false;
            session.refreshHistory();
            session.refreshStatus();
            if (!root.floatingOpen) root.floating.prepareOpen();
            root.floating.open();
        } else if (!popup.visible) {
            root.openPopup();
        }
    }

    function togglePopup() {
        // A click on the icon first deactivates the open popup, which hides
        // it; that same click must not reopen it.
        if (popup.visible || Date.now() - popup.hiddenAt < 300) {
            root.closePopup();
        } else {
            root.openPopup();
        }
    }

    /** Whether typing `text` in the popup or the floating Happy Bot searches: only in the file finder. */
    function searchable(text) {
        return session.finding;
    }

    /** Refresh visible suggestions after a clear from Settings. */
    function refreshAfterHistoryClear() {
        searchDelay.stop();
        root.pendingQuery = "";
        // Keep drafts in the field. Editing or submitting one starts the next lookup.
        if (root.assistantOpen ? session.finding && !session.reader.article && !root.surface.inputText.trim()
                               : root.barFocused && !root.barText)
            session.showRecent();
    }

    /** The panel bar's text changed: search it after a pause, or clear the results. */
    function barEdited(text) {
        if (text && !root.assistantOpen && session.finding) session.stopFinding();
        root.pendingQuery = String(text || "").trim();
        root.acceptAfterSearch = "";
        if (root.pendingQuery.length > 0) {
            searchDelay.restart();
        } else {
            searchDelay.stop();
            session.clearSearch();
            if (root.barFocused) {
                session.showRecent();
            }
        }
    }

    /** Enter in the panel bar: open the selected result, or ask from the Ask row (see the header). */
    function barAccepted(text) {
        if (text.length === 0) {
            if (session.showingRecent && root.barSelectedIndex >= 0 && root.barSelectedIndex < session.hits.length) {
                root.openBarHit(session.hits[root.barSelectedIndex]);
            } else if (session.needsSetup) {
                root.openSettings();
            } else {
                root.openPopup();
            }
            return;
        }
        if (searchDelay.running || session.searching || session.searchedText !== text) {
            searchDelay.stop();
            if (!session.searching || session.searchedText !== text) {
                session.search(text);
            }
            root.acceptAfterSearch = text;
            root.acceptFromBar = true;
            return;
        }
        if (root.barSelectedIndex >= 0 && root.barSelectedIndex < session.hits.length) {
            root.openBarHit(session.hits[root.barSelectedIndex]);
        } else {
            root.askFromBar(text);
        }
    }

    /** Down and Up in the panel bar: through its results and the Ask row; with none, earlier requests. */
    function moveBarSelection(delta) {
        const count = session.hits.length;
        // The empty bar's chips: -1 is the field itself, before the first chip.
        if (root.barText.length === 0 && session.showingRecent && count > 0
                && !(root.barSelectedIndex < 0 && delta < 0)) {
            root.barSelectedIndex = Math.max(-1, Math.min(count - 1, root.barSelectedIndex + delta));
            return;
        }
        if (count === 0 || root.barText.length === 0) {
            root.recall(delta);
            return;
        }
        const position = root.barSelectedIndex < 0 ? count : root.barSelectedIndex;
        const next = Math.max(0, Math.min(count, position + delta));
        root.barSelectedIndex = next === count ? -1 : next;
    }

    /** A result chosen from the panel bar's list. A saved chat opens in the popup; anything else just opens. */
    function openBarHit(hit) {
        if (hit.kind === "quick" && hit.action.type === "conversation") {
            root.fullRepresentationItem.setText("");
            root.openPopup();
            popup.resumeChat(hit.action.target);
            return;
        }
        root.openHit(hit);
    }

    /** The microphone (in the panel bar, the popup or the floating Happy Bot, or the Talk shortcut):
     *  listen, then send what was said to the assistant at once, as the maintainer chose. From the
     *  bar it goes the way of the Ask row (the popup opens with the answer); elsewhere into the open
     *  view. Clicking it again while listening stops and sends what was said so far. */
    function talk(source) {
        if (!session.listening) {
            root.talkSource = source;
        }
        session.talk(function(text) {
            if (source === "bar") {
                root.askFromBar(text);
                return;
            }
            if (!root.floatingOpen && !popup.visible) {
                root.openPopup();
            }
            root.askAssistant(text);
        }, function(message, code) {});
    }

    /** Closing Happy Bot while it listens for it drops the recording; listening for the bar goes on. */
    function cancelTalking() {
        if (session.listening && root.talkSource === "assistant") {
            session.stopListening(true);
        }
    }

    /** The panel bar's Ask row: the popup opens and the assistant gets the text as a request. */
    function askFromBar(text) {
        searchDelay.stop();
        session.clearSearch();
        if (root.fullRepresentationItem) {
            root.fullRepresentationItem.setText("");
        }
        root.openPopup();
        popup.parkChat();
        if (session.busy) popup.setInput(text);
        else root.askAssistant(text);
    }

    function handleEdited(text) {
        root.pendingQuery = String(text || "").trim();
        // The start screen shows an answer, or says Enter will run an instant command, as the user types.
        if (session.onStartScreen && root.pendingQuery.length > 0) commandDelay.restart();
        else {
            commandDelay.stop();
            session.startMatch = null;
        }
        if (session.reader.article && root.pendingQuery.length > 0) {
            session.reader.close();  // typing while reading an article searches again
        }
        root.acceptAfterSearch = "";
        if (root.pendingQuery.length > 0 && root.searchable(root.pendingQuery)) {
            searchDelay.restart();
        } else {
            searchDelay.stop();
            session.clearSearch();
            if (session.finding) {
                session.showRecent();  // the finder's field emptied: back to the recent items
            }
        }
    }

    /** Down and Up through the results in the order shown; past the last one is the Ask row (-1). */
    function moveSelection(delta) {
        const count = session.hits.length;
        // The file finder's recent chips (empty field): -1 is the field itself, before the first chip.
        if (session.showingRecent && count > 0 && !(root.surface.selectedIndex < 0 && delta < 0)) {
            root.surface.selectedIndex = Math.max(-1, Math.min(count - 1, root.surface.selectedIndex + delta));
            return;
        }
        if (count === 0) {
            root.recall(delta);
            return;
        }
        const position = root.surface.selectedIndex < 0 ? count : root.surface.selectedIndex;
        const next = Math.max(0, Math.min(count, position + delta));
        root.surface.selectedIndex = next === count ? -1 : next;
    }

    Timer {
        id: browserHandoff
        property string scheme
        // A layer-shell popup must keep its surface alive until Qt has
        // requested a Wayland activation token for the clicked link.
        interval: 250
        onTriggered: {
            // Some browsers open a new tab in an existing window without using
            // the token. If Happy Bot still has focus, ask KWin to bring it forward.
            if (root.assistantOpen || root.fullRepresentationItem?.inputFocused) {
                session.request("POST", "/open/browser-focus", {scheme: scheme}, () => {}, () => {});
            }
            root.closePopup();
            if (root.barFocused) {
                root.barFocused = false;
                root.wantsInput = false;
            }
        }
    }

    function openLocation(location) {
        const target = String(location || "").trim();
        if (/^https?:\/\//i.test(target) && Qt.openUrlExternally(target)) {
            browserHandoff.scheme = target.substring(0, target.indexOf(":")).toLowerCase();
            browserHandoff.restart();
            return;
        }
        session.openLocation(target);
        root.closePopup();
    }

    /** A file opens; a quick result does its action (an application starts, a window comes forward...).
     *  A saved conversation opens in Happy Bot, which stays open. */
    function openHit(hit) {
        session.rememberWebSearch(session.searchedText);
        if (hit.kind === "photo" && hit.immich_url) {  // an Immich photo opens there; its menu also offers the file
            root.openLocation(hit.immich_url);
            return;
        }  // a photo from Happy Bot's own photo search is a file, opened below
        if (hit.source === "library") {
            session.reader.open(hit.location, hit.title, hit.archive);  // shown in Happy Bot itself, which stays open
            return;
        }
        if (hit.kind === "quick") {
            if (hit.action.type === "bookmark" || hit.action.type === "visited") {
                root.openLocation(hit.action.target);
                return;
            }
            // An instant command that fails is shown in the popup, since nothing else would show it.
            if (hit.action.type === "conversation") {
                searchDelay.stop();
                root.surface.resumeChat(hit.action.target);
                return;
            }
            session.activateQuick(hit, hit.action.type === "command" ? () => root.openPopup() : null);
            root.closePopup();
            return;
        }
        root.openLocation(hit.location);
    }

    /** A file match's menu action: show it in the file manager, copy its path, or start a question about it. */
    function fileAction(hit, action) {
        if (action === "ask") {
            // Leave a finder first: its field searches, while the question belongs in the chat field.
            searchDelay.stop();
            if (session.finding) session.stopFinding();
            root.setInput(i18n("About %1: ", hit.location));
            return;
        }
        session.activateQuick({ kind: "quick", title: hit.title, action: { type: action, target: hit.location } });
        if (action === "reveal") {
            root.closePopup();
        }
    }

    /** Up/Down with no results steps through the requests sent from the bar. */
    function recall(delta) {
        if (root.sentRequests.length === 0) {
            return;
        }
        root.recallIndex = Math.max(0, Math.min(root.sentRequests.length, root.recallIndex + delta));
        root.setInput(root.recallIndex < root.sentRequests.length ? root.sentRequests[root.recallIndex].text : "");
    }

    /** Tab puts the top result's name in the field (an application, a setting, a file). */
    function completeFromTop() {
        if (session.hits.length > 0) {
            root.setInput(session.hits[0].title);
        }
    }

    function handleAccepted(text) {
        if (session.staged.length || session.checkingFiles) {
            root.askAssistant(text);
            return;
        }
        // Fixing selected text: what is typed is an instruction for that text, not a request.
        if (session.selectionFix.fixing !== null) {
            if (text.length > 0) {
                session.selectionFix.rewrite("", text);
                root.clearInput();
            }
            return;
        }
        // Enter before the results for this text are in: act once they are (onSearchingChanged).
        if (text.length > 0 && root.searchable(text)
                && (searchDelay.running || session.searching || session.searchedText !== text)) {
            searchDelay.stop();
            if (!session.searching || session.searchedText !== text) {
                session.search(text);
            }
            root.acceptAfterSearch = text;
            return;
        }
        root.acceptAfterSearch = "";
        if (root.surface.selectedIndex >= 0 && root.surface.selectedIndex < session.hits.length) {
            root.openHit(session.hits[root.surface.selectedIndex]);
            return;
        }
        // On the start screen an instant command ("timer 10m") runs at once, as it would from the panel bar, a
        // sum, conversion, date or character opens the Calculate page with it, and the start of an application's
        // name starts it; the rest goes to the assistant.
        // A web address typed on Home opens "Search the web" with it instead of asking (the maintainer, 2026-12-01).
        if (text.length > 0 && session.onStartScreen && BarInput.isWebAddress(text)) {
            commandDelay.stop();
            session.startMatch = null;
            root.openWebSearch(text);
            return;
        }
        if (text.length > 0 && session.onStartScreen && !session.busy) {
            commandDelay.stop();
            session.matchStart(text, found => {
                session.startMatch = null;
                if (found.command) {
                    root.clearInput();
                    session.activateQuick(found.command, () => root.openPopup());
                    root.closePopup();
                } else if (found.answers.length) {
                    root.openCalculate(text);
                } else if (found.apps.length && found.apps[0].title.toLowerCase().startsWith(text.toLowerCase())) {
                    root.clearInput();  // "firef" + Enter starts Firefox; a sentence naming it still goes to the AI
                    root.openHit(found.apps[0]);
                } else {
                    root.askAssistant(text);
                }
            });
            return;
        }
        root.askAssistant(text);
    }

    /** The Calculate page with `text` in its field, looked up at once (Enter on a sum on the start screen). */
    function openCalculate(text) {
        session.startFinding("calculate");
        root.setInput(text);
        searchDelay.stop();
        session.search(text);
    }

    /** "Search the web" with `text` in its field, looked up at once (Enter on a web address on Home). */
    function openWebSearch(text) {
        session.startFinding("web");
        root.setInput(text);
        searchDelay.stop();
        session.search(text);
    }

    /** Sends `text` to the assistant (Enter with the Ask row selected or no results, or the Ask row clicked). */
    function askAssistant(text) {
        root.acceptAfterSearch = "";
        if (session.finding && text.length > 0) {
            // No match chosen: the assistant searches harder (other words, the whole index, the web's pages).
            const finder = session.finder;
            session.rememberWebSearch(text);
            searchDelay.stop();
            session.stopFinding();
            text = (finder === "web" ? "Search the web for: " : finder === "calculate" ? "Work this out: "
                    : "Find the file: ") + text;
        }
        if (text.length === 0 && session.needsSetup) {
            root.openSettings();
            return;
        }
        if (text.length > 0 && session.ask(BarInput.request(BarInput.parse(text)))) {
            root.sentRequests = root.sentRequests.concat([{ text: text, sent: Date.now() / 1000 }]).slice(-50);
            root.recallIndex = root.sentRequests.length;
            searchDelay.stop();
            session.stopFinding();
            root.clearInput();
        }
    }

    Connections {
        target: Plasmoid
        // The hotkey (the widget's global shortcut): Happy Bot for the application in use.
        function onActivated() {
            if (root.floatingOpen || (!root.floating && (popup.visible || Date.now() - popup.hiddenAt < 300))) {
                root.closePopup();
            } else {
                root.openForApplication();
            }
        }
    }

    // An action that needs approval brings the conversation forward if the
    // popup is open, and the icon's ring asks for attention if it is not.
    Connections {
        target: session
        function onRecoverDraft(message) {
            if (!root.surface.inputText) root.setInput(message);
        }
        function onPendingApprovalsChanged() {
            if (session.pendingApprovals > 0 && (popup.visible || root.floatingOpen)) {
                searchDelay.stop();
                session.stopFinding();
                if (session.chatParked) root.surface.resumeChat(session.conversationId);
            }
        }
    }
    // Fixing selected text: Happy Bot closes so the application can take the
    // paste, and comes back to show why if the paste failed.
    Connections {
        target: session.selectionFix
        function onReplaceStarted() {
            root.closePopup();
        }
        function onReplaceFailed() {
            if (root.floating) {
                root.floating.open();
            } else {
                root.openPopup();
            }
        }
    }
}

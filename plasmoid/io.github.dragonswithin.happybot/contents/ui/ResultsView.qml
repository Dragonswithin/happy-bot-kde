/*
    SPDX-License-Identifier: MIT
*/

pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs

import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PlasmaComponents3
import org.kde.plasma.extras as PlasmaExtras

/**
 * The panel popup and floating assistant share this frame, header and composer.
 * The field sits on the side nearest the launcher with the chat's AI picker.
 *
 * The body shows one thing at a time:
 * - The empty web finder shows WebStartPage.qml. Both finders, Help and System info
 *   keep the user's configured popup dimensions while their contents change.
 *
 * - FILES in the file finder, or while there are results, a search under
 *   way (`session.searchedText`) or a search problem: FileResults.qml (the
 *   matches, scrolling, with an "Ask Happy Bot to find" row pinned below
 *   them). The panel bar's own results show above the bar instead
 *   (PanelResults.qml), never here.
 * - ARTICLE while `session.article` is set (an offline library page
 *   opened from "Search the web"'s offline results): ArticleView.qml. Back returns to the
 *   matches; "Ask about this" starts a request about the article.
 * - SYSTEM while `session.showingSystem` is true (the start screen's
 *   System info button): SystemInfoView.qml, which fills the body and
 *   scrolls. Back or Escape returns to the start screen.
 * - PICTURES while `session.showingPictures` is true (the start screen's
 *   "Make a picture" button): MakePicture.qml, whose "Set up picture
 *   making…" opens the wizard's Image generation step. Back or Escape
 *   returns to the start screen.
 * - FIX while `session.fixing` is set (the "Fix selected text" shortcut):
 *   SelectionFixCard.qml, the selected text with its rewrite buttons and
 *   the result. The field then takes an instruction for the text (main.qml),
 *   and Back or Escape ends it.
 * - ASSISTANT otherwise: the welcome screen or the conversation,
 *   whose rows are TranscriptEntry.qml. It sizes to its content up to
 *   `heightInGridUnits` and then scrolls, keeping the newest part in view.
 *   The welcome becomes the setup wizard's theme step (AssistantWelcome.qml
 *   `firstRun`) while no model is chosen and setup was not skipped, or
 *   after `openSetup` (`revisitingSetup`); its "Start setup" opens
 *   FirstRunSetup.qml in its place (`firstRunWizardOpen`).
 *
 * The conversations drawer slides out to the left of the chat when the user
 * presses its handle, a small arrow tab centred on the chat's left edge
 * (`drawerHandle`); the handle, or Escape, slides it back (`toggleDrawer`;
 * `drawerStandIn` catches a second click made without moving the mouse,
 * which Wayland reports at the handle's old place). It stays closed
 * until opened. Selecting a row resumes that chat, including its in-session
 * draft. In a chat, the Back button (`backButton`) returns to the start
 * screen, as it does from every other view.
 *
 * ResultsPopup.qml wraps this in the popup window; keeping the content in
 * its own item lets it be rendered and checked outside Plasma. `session` is
 * the AssistantSession.qml instance. Selection and visibility rules belong
 * to main.qml; this view only draws `selectedIndex` and reports intent:
 *
 * - `queryEdited(text)`: the text changed. `accepted(text)`: Enter, trimmed.
 *   `askRequested(text)`: the Ask row under the results was clicked, which
 *   always asks the assistant whatever result is selected, or one of the
 *   answer buttons the assistant offered in the conversation.
 *   `talkRequested()`: the microphone in the field (shown when
 *   `session.voiceEnabled`), to start or stop listening. `selectionMove(delta)`: Down (+1) or Up (-1).
 *   `completeRequested()`: Tab, to complete the text from the top result. Escape
 *   clears the text, or closes when it is already empty (`closeRequested`).
 * - `resultActivated(hit)`: a clicked file match or quick result.
 * - `fileActionRequested(hit, action)`: a file match's menu (right-click,
 *   or the Menu key or Shift+F10 on the selected match):
 *   "reveal" (show in folder), "copy" (its path) or "ask" (about it). A
 *   file match can also be dragged into another application, and files
 *   dropped into chat are staged in its composer.
 * - `hitActivated(location)`: a link clicked in an answer.
 * - `closeRequested`, `settingsRequested`: the Close button, and the Settings
 *   (gear) button in the header or an "Open settings" button on a setup card.
 *
 * The view sets its own width and height: Plasma's popup window follows its
 * content's actual size, not its implicit size.
 */
AssistantSurface {
    id: view

    required property var session
    // A full desktop capture includes overlays. Let the desktop draw through the
    // transparent popup while keeping its window open and its draft intact.
    opacity: (session.capturing && !session.helpWindow) || movePreview.item?.visible ? 0 : 1
    property bool useRobotMascot: false
    readonly property string robotStyle: session.ui?.robot_style ?? "pip"
    nativeLook: !useRobotMascot
    accent: Look.assistantAccent(useRobotMascot, robotStyle, Kirigami.Theme.highlightColor)
    readonly property string assistantIcon: Look.assistantIcon(useRobotMascot, robotStyle)
    property bool fieldAtBottom: false
    property bool backAtTop: false
    readonly property alias inputText: field.text
    property int selectedIndex: -1
    property int widthInGridUnits: 30
    property int heightInGridUnits: 26

    readonly property bool hasHits: session.hits.length > 0
    readonly property bool helpVisible: !!session.helpDraft
    readonly property bool hasSearchError: session.searchError.length > 0
    readonly property bool fixVisible: session.fixing !== null
    readonly property bool articleVisible: !fixVisible && session.article !== null
    readonly property bool tasksVisible: !fixVisible && !articleVisible && session.showingTasks
    readonly property bool picturesVisible: !fixVisible && !articleVisible && session.showingPictures
    readonly property bool systemVisible: !fixVisible && !articleVisible && session.showingSystem
    readonly property bool filesVisible: !fixVisible && !articleVisible && !systemVisible && !tasksVisible && !picturesVisible && (hasHits || hasSearchError || session.finding
        || session.searchedText.length > 0)
    readonly property bool conversationVisible: !filesVisible && !fixVisible && !articleVisible && !systemVisible && !tasksVisible
        && !picturesVisible
    readonly property bool welcomeVisible: conversationVisible && !helpVisible && (session.chatParked || session.entries.count === 0)
    property bool historyOpen: false
    Shortcut {
        sequence: "Escape"
        enabled: view.historyOpen && view.sidebarVisible && !!view.Window.window?.active
        onActivated: {
            view.historyOpen = false;  // Escape closes the drawer; the chat stays
            view.focusInput();
        }
    }
    property bool firstRunWizardOpen: false
    property bool revisitingSetup: false
    readonly property bool setupAvailable: session.uiLoaded && session.status !== "offline"
    readonly property bool firstRunVisible: welcomeVisible && setupAvailable
        && (revisitingSetup || (session.needsSetup && session.ui.first_run_skipped !== true))
    // The conversations drawer belongs to chats and to Make a picture, whose sessions it also lists.
    readonly property bool chatNavigationVisible: (conversationVisible || picturesVisible) && !helpVisible && !firstRunVisible
        && !firstRunWizardOpen
    onChatNavigationVisibleChanged: if (!chatNavigationVisible) historyOpen = false
    // The conversation list is a drawer: open only while the user has it open (its handle, `drawerHandle`).
    readonly property bool sidebarVisible: chatNavigationVisible && historyOpen
    readonly property var drawerChats: {
        const rows = session.history.slice();
        const id = session.conversationId;
        if ((session.hasTranscript || (id && session.chatDrafts[id])) && !rows.some(row => row.id === id)) {
            rows.unshift({id, title: session.conversationTitle || (session.entries.count ? session.entries.get(0).text : "") || i18n("Chat with Happy Bot")});
        }
        if (session.chatDrafts[""] && !rows.some(row => row.id === ""))
            rows.unshift({id: "", title: i18n("Unsent message")});
        return rows;
    }
    property bool windowPinned: false
    property bool startOnNextOpen: false
    property double hiddenAt: 0
    function popupHidden() {
        windowPinned = false;
        hiddenAt = Date.now();
        historyOpen = false;
    }
    function prepareOpen(now) {
        const closedWithX = startOnNextOpen;
        startOnNextOpen = false;
        if (closedWithX || (hiddenAt && now - hiddenAt > 30000)) parkChat();
        hiddenAt = 0;
        if (!closedWithX && session.pendingApprovals && session.chatParked) resumeChat(session.conversationId);
    }
    function closingPopup() {
        if (!conversationVisible || helpVisible) parkChat();
    }
    function rememberInput() {
        if (!conversationVisible || helpVisible) return;
        if (!session.chatParked || inputText)
            session.saveChatDraft(session.chatParked ? "" : session.conversationId, inputText);
    }
    // Slide the conversations drawer out or back (its handle, `drawerHandle`, and `drawerStandIn`).
    function toggleDrawer() {
        const from = drawerHandle.mapToItem(drawerStandIn.parent, 0, 0);
        drawerStandIn.x = from.x;
        drawerStandIn.y = from.y;
        drawerStandIn.width = drawerHandle.width;
        drawerStandIn.height = drawerHandle.height;
        drawerStandIn.pointerAt = drawerPointer.point.position;
        drawerStandIn.armed = drawerPointer.hovered;
        if (sidebarVisible) {
            historyOpen = false;
        } else {
            historyOpen = true;
            session.refreshHistory();
        }
    }

    function parkChat() {
        historyOpen = false;
        ++session.conversationLoad;
        rememberInput();
        session.chatParked = true;
        session.dismissHelpDraft();
        session.stopFinding();
        if (!session.replacing) session.stopFixing();
        clearInput();
    }
    /** "Setup wizard…" (the right-click menus, `happy-bot app setup`): park the chat so the welcome
     *  shows, then show the wizard's first step; a wizard already open keeps its place. With `step`
     *  (Settings' Setup page, `happy-bot app setup --step`), the wizard opens on that step. */
    function openSetup(step = "") {
        parkChat();
        if (step) {
            setupStep = "";
            setupStep = step;  // a change, even when asked for the same step again
            firstRunWizardOpen = true;
        } else if (!firstRunWizardOpen) {
            revisitingSetup = true;
        }
        welcomeArea.contentY = 0;
    }
    property string setupStep: ""  // the step the wizard should show (FirstRunSetup.qml `step`)
    function resumeChat(id) {
        rememberInput();
        if (!id && !session.busy && session.conversationId) {
            session.chatParked = true;
            session.stopFinding();
            session.stopFixing();
            setInput(session.chatDrafts[""] || "");
            session.saveChatDraft("", "");
        } else {
            session.openConversation(id, () => setInput(session.chatDrafts[id] || ""));
        }
        focusInput();
    }
    readonly property int sidebarWidth: Kirigami.Units.gridUnit * 15
    // The width the conversation list takes in the window now (its item below), for the windows that keep the
    // chat still while it slides out (PositionedWindow.qml `leftExtra`).
    readonly property int sidebarShownWidth: sidebarVisible ? sidebarWidth : 0
    // The chat's own width, without the list. It never changes as the list opens or closes, so where the
    // chat starts can be worked out from it at any moment, even half way through that change.
    readonly property int mainWidth: Kirigami.Units.gridUnit * widthInGridUnits
    readonly property string query: inputText.trim()
    readonly property bool webStartVisible: filesVisible && session.finder === "web" && !query.length
    property string setupFeature: ""
    onFilesVisibleChanged: if (!filesVisible) setupFeature = ""
    Connections {
        target: view.session
        function onFinderChanged() { view.setupFeature = ""; }
    }
    function finishSearchSetup() {
        setupFeature = "";
        session.refreshStatus();
        if (query) session.search(query);
        else session.showRecent();
        focusInput();
    }
    property int webStartIndex: -1
    onWebStartVisibleChanged: webStartIndex = -1
    readonly property int maximumHeight: Kirigami.Units.gridUnit * heightInGridUnits
    readonly property bool fullSizeTool: firstRunWizardOpen || session.finding || articleVisible || systemVisible || tasksVisible || picturesVisible
        || helpVisible || (conversationVisible && !welcomeVisible && session.helpChat)
    readonly property real contentHeight: fixVisible
        ? fixCard.naturalHeight + inset * 2
        : filesVisible
        ? fileResults.naturalHeight
        : welcomeVisible
            ? welcomeArea.contentHeight
            : transcriptColumn.implicitHeight + view.inset * 2
    readonly property real bodyHeight: sidebarVisible
        ? Math.max(contentHeight, Math.min(historyHeader.height + historyColumn.implicitHeight, Kirigami.Units.gridUnit * 16))
        : contentHeight

    property var windowPosition: null
    signal windowMoved(point position)
    readonly property bool windowMoveInProgress: movePreview.active

    function previewWindowMove(position) {
        if (!view.Window.window?.visible)
            return;
        const firstMove = !movePreview.active;
        movePreview.active = true;
        const preview = movePreview.item;
        preview.place(position.x, position.y);
        if (firstMove) {
            Qt.callLater(() => {
                if (!view.Window.window?.visible || !preview || movePreview.item !== preview)
                    return;
                view.grabToImage(result => {
                    if (preview && movePreview.item === preview)
                        preview.snapshot = result;
                });
            });
        }
    }

    function endWindowMove() {
        movePreview.active = false;
    }

    Loader {
        id: movePreview
        active: false
        sourceComponent: PopupMovePreview {
            screen: view.Window.window?.screen ?? null
            width: Math.round(view.width)
            height: Math.round(view.height)
        }
    }

    signal queryEdited(string text)
    signal accepted(string text)
    signal askRequested(string text)
    signal talkRequested()
    signal selectionMove(int delta)
    signal completeRequested()
    signal hitActivated(string location)
    signal resultActivated(var hit)
    signal fileActionRequested(var hit, string action)

    Dialogs.FileDialog {
        // A chooser is an ordinary window: belong to Happy Bot's own window, and let it step below
        // the chooser while open (PositionedWindow.qml). Not set by default for a dialog inside an item.
        parentWindow: view.Window.window
        onVisibleChanged: parentWindow?.chooserVisible?.(visible)
        id: attachmentPicker
        objectName: "attachmentPicker"
        title: i18n("Attach files")
        fileMode: Dialogs.FileDialog.OpenFiles
        onAccepted: view.session.stageFiles(selectedFiles.map(url => decodeURIComponent(String(url).replace(/^file:\/\//, ""))))
    }
    DropArea {
        anchors.fill: parent
        enabled: view.conversationVisible && !view.session.busy
        keys: ["text/uri-list"]
        onDropped: drop => {
            const paths = (drop.urls || []).filter(url => String(url).startsWith("file:///")).map(url => decodeURIComponent(String(url).replace(/^file:\/\//, "")));
            if (paths.length > 0) {
                view.session.stageFiles(paths);
                drop.accept(Qt.CopyAction);
            }
        }
    }
    signal closeRequested()
    signal settingsRequested()

    width: implicitWidth
    height: implicitHeight
    implicitWidth: Kirigami.Units.gridUnit * widthInGridUnits + (sidebarVisible ? sidebarWidth : 0)
    // Rounded, and computed only from exact sizes (plain columns, never a
    // ListView's estimated contentHeight): the popup window resizes to this,
    // and anything that changed with the window's size would make it jump.
    implicitHeight: fullSizeTool ? maximumHeight : Math.round(Math.min(maximumHeight, inputBar.height
        + viewHeadingRow.implicitHeight + nudge.height + bodyHeight + bottomActions.height))

    function focusInput() {
        inputBar.forceFieldFocus();
    }

    function clearInput() {
        inputBar.text = "";
    }

    function setInput(text) {
        inputBar.text = text;
        inputBar.cursorPosition = text.length;
    }

    // The selected match's row answers this by opening its own menu.
    function openSelectedMenu() {
        if (setupFeature) return;
        if (webStartVisible) webStart.openSelectedMenu();
        else fileResults.openSelectedMenu();
    }

    function moveInField(delta) {
        if (setupFeature) return;
        if (webStartVisible)
            webStartIndex = Math.max(-1, Math.min(webStart.itemCount - 1, webStartIndex + delta));
        else
            selectionMove(delta);
    }

    function acceptField() {
        if (setupFeature) return;
        if (webStartVisible) webStart.activateSelected();
        else accepted(query);
    }

    PopupDragArea {
        anchors.fill: parent
        popup: view
    }

    // The title and window controls sit directly on the popup background.
    Item {
        id: viewHeadingRow

        readonly property var heading: {
            if (view.firstRunWizardOpen)
                return { text: i18n("Happy Bot setup"), icon: view.assistantIcon };
            if (view.fixVisible)
                return { text: i18n("Fix selected text"), icon: "document-edit" };
            if (view.articleVisible)
                return { text: view.session.article?.shelf || i18n("Offline library"), icon: "documentation" };
            if (view.tasksVisible)
                return { text: i18n("Tasks"), icon: "view-task" };
            if (view.picturesVisible)
                return { text: i18n("Make a picture"), icon: "draw-brush" };
            if (view.systemVisible)
                return { text: i18n("System info"), icon: "speedometer" };
            if (view.filesVisible) {
                return view.session.finder === "web"
                    ? { text: i18n("Search the web"), icon: "globe" }
                    : { text: i18n("Find a file"), icon: "folder-open-symbolic" };
            }
            if (view.helpVisible || (!view.welcomeVisible && view.session.helpChat)) {
                const app = view.session.helpWindow?.app;
                return { text: app ? i18n("Help with %1", app) : i18n("Desktop help"), icon: "help-contents" };
            }
            if (!view.welcomeVisible && view.session.hasTranscript) {
                const chat = view.session.history.find(item => item.id === view.session.conversationId);
                return { text: chat?.title || view.session.conversationTitle || i18n("Chat with Happy Bot"), icon: view.assistantIcon };
            }
            return { text: i18n("Start screen"), icon: view.assistantIcon };
        }

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: implicitHeight

        implicitHeight: titleActions.implicitHeight + Math.ceil(Kirigami.Units.smallSpacing / 2)

        RowLayout {
            id: titleActions
            anchors.fill: parent
            anchors.leftMargin: view.inset
            anchors.rightMargin: view.inset
            anchors.topMargin: Math.ceil(Kirigami.Units.smallSpacing / 2)
            spacing: Kirigami.Units.smallSpacing

            Kirigami.Icon {
                source: viewHeadingRow.heading.icon
                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                Layout.preferredHeight: Kirigami.Units.iconSizes.small
            }

            PlasmaComponents3.Label {
                objectName: "viewHeading"
                Layout.maximumWidth: view.width * 0.5
                elide: Text.ElideRight
                text: viewHeadingRow.heading.text
                textFormat: Text.PlainText
                Accessible.role: Accessible.Heading
                font.pointSize: Kirigami.Theme.defaultFont.pointSize
                font.weight: Font.DemiBold
            }

            ThemedControls.BusyIndicator {
                running: view.conversationVisible && view.session.busy
                visible: running
                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                Layout.preferredHeight: Kirigami.Units.iconSizes.small
            }

            PlasmaComponents3.Label {
                Layout.fillWidth: true
                text: view.conversationVisible && view.session.busy ? view.session.statusText : ""
                elide: Text.ElideRight
                font: Kirigami.Theme.smallFont
                opacity: 0.7
            }

            ThemedControls.ToolButton {
                text: i18n("Stop")
                visible: view.session.busy && view.conversationVisible
                onClicked: view.session.cancel()
            }

            RowLayout {
                id: topBackSlot
                visible: view.backAtTop
            }

            ThemedControls.ToolButton {
                objectName: "windowPin"
                Layout.preferredHeight: Kirigami.Units.gridUnit * 1.5
                icon.name: "pin"
                text: checked ? i18n("Unpin window") : i18n("Pin window")
                display: QQC2.AbstractButton.IconOnly
                checkable: true
                // A click toggles `checked` itself, which would end a plain binding; this one keeps the
                // button on `windowPinned` when the window unpins on its own (`popupHidden`).
                Binding on checked { value: view.windowPinned }
                onClicked: view.windowPinned = checked
                AssistantToolTip {
                    nativeLook: view.nativeLook
                    accent: view.accent
                    text: parent.text
                    visible: parent.hovered || parent.visualFocus
                }
            }

            ThemedControls.ToolButton {
                Layout.preferredHeight: Kirigami.Units.gridUnit * 1.5
                objectName: "assistantClose"
                icon.name: "window-close"
                text: i18n("Close (Esc)")
                display: QQC2.AbstractButton.IconOnly
                AssistantToolTip {
                    nativeLook: view.nativeLook
                    accent: view.accent
                    text: parent.text
                    visible: parent.hovered
                }
                onClicked: {
                    view.startOnNextOpen = true;
                    view.closeRequested();
                }
            }
        }
    }

    Item {
        id: bottomActions
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: !view.backAtTop && !view.fieldAtBottom && backButton.visible ? backButton.implicitHeight + Kirigami.Units.smallSpacing : 0

        RowLayout {
            id: bottomRow
            anchors.left: parent.left
            anchors.leftMargin: Kirigami.Units.largeSpacing
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    ThemedControls.ToolButton {
        id: backButton
        objectName: "assistantBack"
        parent: view.backAtTop ? topBackSlot : view.fieldAtBottom ? composer : bottomRow
        Layout.row: 0
        Layout.column: 0
        // In a chat, Back returns to the start screen (the chat is kept, and listed in the drawer).
        readonly property bool inChat: view.conversationVisible && !view.welcomeVisible
        visible: view.session.finding || view.fixVisible || view.systemVisible || view.tasksVisible || view.picturesVisible
            || view.helpVisible || view.articleVisible || inChat
        icon.name: "go-previous"
        text: i18n("Back")
        AssistantToolTip {
            nativeLook: view.nativeLook
            accent: view.accent
            text: parent.text
            visible: parent.hovered
        }
        onClicked: {
            if (view.helpVisible) {
                view.session.dismissHelpDraft();
                view.clearInput();
                view.focusInput();
            } else if (view.fixVisible) {
                view.session.stopFixing();
            } else if (view.tasksVisible) {
                if (!tasksPage.back()) view.session.stopFinding();
            } else if (view.picturesVisible) {
                view.session.stopFinding();
            } else if (view.systemVisible) {
                if (!systemInfo.back()) view.session.closeSystemInfo();
            } else if (view.articleVisible) {
                if (!articleView.back()) {  // back through the pages followed, then to the matches
                    view.session.closeArticle();
                }
            } else if (view.session.finding) {
                view.session.stopFinding();
            } else if (inChat) {
                view.parkChat();
                view.focusInput();
            }
        }
    }

    // --- composer --------------------------------------------
    Item {
        id: inputBar

        property alias text: field.text
        property alias cursorPosition: field.cursorPosition

        function forceFieldFocus() {
            field.forceActiveFocus();
        }

        anchors.left: parent.left
        anchors.right: parent.right
        // At the bottom or the top by y. Switching anchors.top and anchors.bottom at run time
        // (the floating button moving across the screen's middle) left the band anchored to both
        // for a moment: it stretched over the whole view and kept that height, hiding everything
        // but the field (tests/tst_FieldSide.qml).
        y: view.fieldAtBottom ? view.height - height : viewHeadingRow.height
        height: implicitHeight
        implicitHeight: view.firstRunWizardOpen ? 0 : composer.implicitHeight + composer.anchors.topMargin + composer.anchors.bottomMargin

        GridLayout {
            id: composer
            rows: 1
            anchors.fill: parent
            anchors.margins: Kirigami.Units.largeSpacing
            anchors.leftMargin: view.inset + Math.max(0, view.width - Kirigami.Units.gridUnit * view.widthInGridUnits)
            anchors.rightMargin: view.inset
            columnSpacing: Kirigami.Units.largeSpacing

            AttachmentTray {
                Layout.row: 1
                Layout.column: 1
                Layout.columnSpan: 3
                Layout.fillWidth: true
                visible: view.conversationVisible && hasContent
                session: view.session
            }

            PlasmaExtras.SearchField {
                id: field
                objectName: "assistantSearchField"
                visible: !view.firstRunVisible && !view.firstRunWizardOpen
                readOnly: !!view.session.loadingChatId
                Layout.row: 0
                Layout.column: 2
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredHeight: Math.max(implicitHeight, Kirigami.Units.gridUnit * 2)
                background: Rectangle {
                    readonly property bool buttonsOnLeft: field.effectiveHorizontalAlignment === TextInput.AlignRight
                    readonly property var margins: ({
                        left: Kirigami.Units.smallSpacing + (buttonsOnLeft ? fieldButtons.width : 0),
                        right: Kirigami.Units.smallSpacing + (buttonsOnLeft ? 0 : fieldButtons.width),
                        top: 0, bottom: 0
                    })
                    color: Kirigami.Theme.backgroundColor
                    radius: Kirigami.Units.cornerRadius * 2
                    border.color: field.activeFocus ? view.accent : Qt.alpha(Kirigami.Theme.textColor, 0.25)
                }
                rightActions: []
                // Draw the microphone as full-colour artwork in the field. Plasma's
                // action delegate can render a themed, monochrome microphone.
                Row {
                    id: fieldButtons
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    anchors.margins: 1
                    spacing: Kirigami.Units.smallSpacing
                    LayoutMirroring.enabled: field.effectiveHorizontalAlignment === TextInput.AlignRight

                    component FieldButton: ThemedControls.ToolButton {
                        height: fieldButtons.height
                        width: implicitHeight
                        focusPolicy: Qt.TabFocus
                        AssistantToolTip {
                            nativeLook: view.nativeLook
                            accent: view.accent
                            text: parent.text
                            visible: parent.hovered || parent.activeFocus
                        }
                    }
                    FieldButton {
                        visible: view.conversationVisible
                        enabled: !view.session.busy && !view.session.checkingFiles
                        icon.name: "mail-attachment"
                        objectName: "attachFiles"
                        text: i18n("Attach files")
                        display: QQC2.AbstractButton.IconOnly
                        onClicked: attachmentPicker.open()
                    }
                    FieldButton {
                        display: QQC2.AbstractButton.IconOnly
                        icon.name: "go-next"
                        icon.width: Kirigami.Units.iconSizes.sizeForLabels
                        icon.height: Kirigami.Units.iconSizes.sizeForLabels
                        text: view.selectedIndex >= 0 ? i18n("Open selected result") : i18n("Send request")
                        enabled: field.text.trim().length > 0 && !view.session.helpPending
                        onClicked: view.accepted(field.text.trim())
                    }
                    FieldButton {
                        visible: view.session.voiceEnabled
                        enabled: !view.session.helpPending
                        text: view.session.listening ? i18n("Stop listening") : i18n("Talk to Happy Bot")
                        Accessible.name: text
                        Accessible.checkable: true
                        Accessible.checked: view.session.listening
                        onClicked: view.talkRequested()
                        contentItem: Item {
                            implicitWidth: Kirigami.Units.iconSizes.sizeForLabels
                            implicitHeight: implicitWidth
                            MicrophoneIcon {
                                anchors.centerIn: parent
                                width: parent.implicitWidth
                                height: width
                                accent: view.accent
                                nativeLook: view.nativeLook
                                recording: view.session.listening
                            }
                        }
                    }
                }
                placeholderText: view.session.listening ? i18n("Listening… talk, then pause")
                    : view.session.voiceProblem.length > 0 ? view.session.voiceProblem
                    : view.helpVisible ? i18n("Ask your question…")
                    : view.fixVisible ? i18n("Or say what to do with the text…")
                    : view.session.finder === "web" ? i18n("Search the web…")
                    : view.session.finding ? i18n("Type an app or file name…") : i18n("Ask or search anything…")
                onTextChanged: view.queryEdited(text)
                Keys.onReturnPressed: view.acceptField()
                Keys.onEnterPressed: view.acceptField()
                Keys.onDownPressed: view.moveInField(1)
                Keys.onUpPressed: view.moveInField(-1)
                Keys.onTabPressed: event => {
                    if (view.webStartVisible || view.setupFeature || view.firstRunWizardOpen) event.accepted = false;
                    else view.completeRequested();
                }
                // The Menu key (or Shift+F10) opens the selected match's actions, as a right-click does.
                Keys.onMenuPressed: view.openSelectedMenu()
                Keys.onPressed: event => {
                    if (event.key === Qt.Key_F10 && (event.modifiers & Qt.ShiftModifier)) {
                        view.openSelectedMenu();
                        event.accepted = true;
                    }
                }
                Keys.onEscapePressed: {
                    if (view.setupFeature) {
                        view.setupFeature = "";
                    } else if (view.historyOpen) {
                        view.historyOpen = false;
                    } else if (text.length > 0) {
                        text = "";
                    } else if (view.helpVisible) {
                        view.session.dismissHelpDraft();
                    } else if (view.fixVisible) {
                        view.session.stopFixing();
                        view.closeRequested();
                    } else if (view.articleVisible) {
                        view.session.closeArticle();
                    } else if (view.tasksVisible) {
                        if (!tasksPage.back()) view.session.stopFinding();
                    } else if (view.picturesVisible) {
                        view.session.stopFinding();
                    } else if (view.systemVisible) {
                        if (!systemInfo.back()) view.session.closeSystemInfo();
                    } else if (view.session.finding) {
                        view.session.stopFinding();
                    } else {
                        view.closeRequested();
                    }
                }
            }

            RowLayout {
                Layout.row: 0
                Layout.column: 3
                spacing: Kirigami.Units.smallSpacing
                // Not on setup's start screen or in the wizard: there is nothing to send yet, as with the field.
                visible: !view.firstRunVisible && !view.firstRunWizardOpen

                ModelPicker {
                    nativeLook: view.nativeLook
                    accent: view.accent
                    session: view.session
                }

                ContextMeter {
                    objectName: "assistantContextMeter"
                    visible: view.conversationVisible && !view.session.chatParked && !!view.session.contextModel
                    nativeLook: view.nativeLook
                    accent: view.accent
                    session: view.session
                }
            }
        }
    }

    MascotNudge {
        id: nudge
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: view.fieldAtBottom ? viewHeadingRow.bottom : inputBar.bottom
        kind: view.session.nudges?.[0] || ""
        needsSetup: view.session.needsSetup
        accent: view.accent
        // Never over setup (its theme step or the wizard): a nudge is about the computer, not about setting up.
        visible: suggestion !== null && view.conversationVisible && !view.helpVisible && !view.session.busy && !view.session.listening
                 && !view.session.pendingApprovals && view.inputText.length === 0
                 && !view.firstRunVisible && !view.firstRunWizardOpen
        height: visible ? implicitHeight : 0
        onChosen: message => view.askRequested(message)
        onSetupRequested: view.settingsRequested()
        onDismissRequested: kind => {
            view.session.request("POST", "/icon/nudge/dismiss", { kind: kind }, () => {}, data => {
                if (nudge.kind === kind) nudge.problem = data.error || i18n("Could not dismiss this nudge.");
            });
        }
    }

    // --- body -----------------------------------------------------------------
    Item {
        id: body

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: nudge.bottom
        anchors.bottom: view.fieldAtBottom ? inputBar.top : bottomActions.top
        clip: true

        // --- sidebar: saved conversations ---------------------------------
        Rectangle {
            id: sidebar
            objectName: "conversationDrawer"
            z: 2
            clip: true
            color: Qt.tint(Kirigami.Theme.backgroundColor, Qt.alpha(view.accent, 0.065))
            property real reveal: 0
            // Start just inside the window's 1-pixel border (AssistantSurface.qml), which a child would
            // otherwise paint over: the drawer's fill hid the window's left edge.
            x: view.border.width + (reveal - 1) * width
            NumberAnimation on reveal {
                running: sidebar.visible
                from: 0; to: 1
                duration: Kirigami.Units.shortDuration
                easing.type: Easing.OutCubic
            }
            enabled: view.sidebarVisible

            anchors.top: parent.top
            anchors.bottom: parent.bottom
            width: Math.max(0, view.sidebarShownWidth - view.border.width)  // its right edge stays where the
                                                                           // windows keep the chat still
            visible: view.sidebarVisible

            PlasmaComponents3.Label {
                id: historyHeader
                anchors.left: parent.left
                anchors.right: parent.right
                leftPadding: view.inset
                topPadding: view.inset
                bottomPadding: Kirigami.Units.smallSpacing
                text: view.drawerChats.length ? i18n("Conversations") : i18n("No previous chats")
                font: Kirigami.Theme.smallFont
                opacity: 0.78
                elide: Text.ElideRight
            }

            PopupScrollView {
                popup: view
                anchors.top: historyHeader.bottom
                anchors.bottom: parent.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.rightMargin: 1

                Flickable {

                    acceptedButtons: Qt.NoButton
                    contentWidth: width
                    contentHeight: historyColumn.implicitHeight
                    clip: true

                    Column {
                        id: historyColumn

                        width: parent.width
                        topPadding: Kirigami.Units.smallSpacing
                        bottomPadding: Kirigami.Units.smallSpacing

                        Repeater {
                            model: view.drawerChats

                            PlasmaComponents3.ItemDelegate {
                                id: saved
                                objectName: "conversation-" + modelData.id

                                required property var modelData

                                x: Kirigami.Units.smallSpacing
                                width: historyColumn.width - x * 2
                                padding: Kirigami.Units.largeSpacing
                                background: Rectangle {
                                    radius: Kirigami.Units.cornerRadius * 2
                                    color: saved.highlighted ? Qt.alpha(view.accent, 0.14)
                                        : saved.hovered ? Qt.alpha(Kirigami.Theme.textColor, 0.07) : "transparent"
                                    border.color: saved.visualFocus ? view.accent : "transparent"
                                }
                                // A picture session (Make a picture) opens there; a chat opens here.
                                readonly property bool pictures: modelData.kind === "pictures"
                                Accessible.name: pictures ? i18n("Pictures: %1", modelData.title) : i18n("Conversation: %1", modelData.title)
                                highlighted: pictures ? view.picturesVisible && modelData.id === view.session.pictureSession
                                                      : !view.picturesVisible && modelData.id === view.session.conversationId
                                enabled: pictures || !view.session.busy || modelData.id === view.session.conversationId
                                onClicked: {
                                    if (pictures) {
                                        view.session.showPictures(modelData.id);  // the drawer stays as it is
                                    } else {
                                        view.resumeChat(modelData.id);
                                    }
                                }
                                AssistantToolTip {
                                    nativeLook: view.nativeLook
                                    accent: view.accent
                                    text: saved.modelData.title
                                    visible: parent.hovered && titleLabel.truncated
                                }

                                contentItem: RowLayout {
                                    spacing: Kirigami.Units.smallSpacing

                                    Kirigami.Icon {
                                        source: saved.pictures ? "draw-brush" : "dialog-messages"
                                        Layout.alignment: Qt.AlignTop
                                        Layout.preferredWidth: Kirigami.Units.iconSizes.small
                                        Layout.preferredHeight: Kirigami.Units.iconSizes.small
                                        opacity: 0.65
                                    }

                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        Layout.minimumWidth: 0
                                        spacing: Kirigami.Units.smallSpacing / 2

                                        PlasmaComponents3.Label {
                                            id: titleLabel
                                            Layout.fillWidth: true
                                            text: saved.modelData.title || i18n("Untitled")
                                            font.weight: saved.highlighted ? Font.DemiBold : Font.Normal
                                            elide: Text.ElideRight
                                            textFormat: Text.PlainText
                                        }

                                        PlasmaComponents3.Label {
                                            Layout.fillWidth: true
                                            text: view.session.busy && saved.highlighted ? i18n("Reply in progress")
                                                : view.session.chatDrafts[saved.modelData.id] ? i18n("Draft")
                                                : saved.modelData.updated ? Look.when(saved.modelData.updated) : ""
                                            elide: Text.ElideRight
                                            font: Kirigami.Theme.smallFont
                                            opacity: 0.6
                                        }
                                    }

                                    ThemedControls.ToolButton {
                                        icon.name: "pin"
                                        text: saved.modelData.pinned ? i18n("Unpin") : i18n("Pin: keep it at the top and never expire it")
                                        display: QQC2.AbstractButton.IconOnly
                                        checkable: true
                                        checked: saved.modelData.pinned === true
                                        visible: !!saved.modelData.updated && (saved.hovered || saved.highlighted || checked)
                                        Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                                        Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                                        AssistantToolTip {
                                            nativeLook: view.nativeLook
                                            accent: view.accent
                                            text: parent.text
                                            visible: parent.hovered
                                        }
                                        onToggled: view.session.pinConversation(saved.modelData.id, checked)
                                    }

                                    ThemedControls.ToolButton {
                                        icon.name: "edit-delete"
                                        text: saved.pictures ? i18n("Delete these pictures") : i18n("Delete this conversation")
                                        display: QQC2.AbstractButton.IconOnly
                                        visible: !!saved.modelData.updated && (saved.hovered || saved.highlighted)
                                        Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                                        Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                                        AssistantToolTip {
                                            nativeLook: view.nativeLook
                                            accent: view.accent
                                            text: parent.text
                                            visible: parent.hovered
                                        }
                                        onClicked: view.session.deleteConversation(saved.modelData.id)
                                    }
                                }
                            }
                        }
                    }
                }
            }

            Kirigami.Separator {
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                opacity: 0.45
            }
        }

        // The drawer's handle: a small arrow tab, centred on the chat's left edge (or the drawer's right edge
        // while it is open). It slides the conversation list out to the left and back; nothing else.
        ThemedControls.ToolButton {
            id: drawerHandle
            objectName: "drawerHandle"
            z: 3
            visible: view.chatNavigationVisible
            // Clear of the window's rounded border; the same gap open or closed, so the handle stays put.
            readonly property int edgeGap: Kirigami.Units.smallSpacing
            x: (view.sidebarVisible ? sidebar.width : 0) + edgeGap
            anchors.verticalCenter: content.verticalCenter
            width: Kirigami.Units.gridUnit
            height: Kirigami.Units.gridUnit * 3
            leftPadding: 0
            rightPadding: 0
            icon.name: view.sidebarVisible ? "go-next" : "go-previous"
            icon.width: Kirigami.Units.iconSizes.small
            icon.height: Kirigami.Units.iconSizes.small
            display: QQC2.AbstractButton.IconOnly
            text: view.sidebarVisible ? i18n("Hide conversations") : i18n("Show conversations")
            Accessible.name: text
            onClicked: view.toggleDrawer()
            AssistantToolTip {
                accent: view.accent
                text: parent.text
                visible: parent.hovered || parent.visualFocus
            }
        }

        // Wayland gives a click no position of its own: the app uses the last pointer position the compositor
        // sent, measured from the window's corner. The drawer grows or shrinks the window on its left, which
        // moves that corner, so a click with the mouse held still lands where the handle was, not where it is.
        // This stand-in keeps the handle's old place until the pointer next moves (`drawerPointer`), so a
        // second click without moving the mouse still toggles the drawer. If the compositor does report the
        // new position, the stand-in turns itself off at once.
        MouseArea {
            id: drawerStandIn
            objectName: "drawerStandIn"
            property bool armed: false
            property point pointerAt
            z: 4
            visible: armed && drawerHandle.visible
            acceptedButtons: Qt.LeftButton
            onClicked: view.toggleDrawer()
        }
        HoverHandler {
            id: drawerPointer
            onPointChanged: {
                const at = point.position;
                if (drawerStandIn.armed && (Math.abs(at.x - drawerStandIn.pointerAt.x) > 0.5
                        || Math.abs(at.y - drawerStandIn.pointerAt.y) > 0.5))
                    drawerStandIn.armed = false;
            }
            onHoveredChanged: if (!hovered) drawerStandIn.armed = false
        }

        // --- files or conversation -----------------------------------------
        Item {
            id: content

            // Room for the drawer's handle on the left, so it never covers the chat.
            anchors.leftMargin: drawerHandle.visible ? drawerHandle.width + drawerHandle.edgeGap : 0
            anchors.left: view.sidebarVisible ? sidebar.right : parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.bottom: parent.bottom

            Flow {
                id: setupActions
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.leftMargin: view.inset
                anchors.rightMargin: view.inset
                spacing: Kirigami.Units.smallSpacing
                visible: view.filesVisible && view.session.finding && !view.setupFeature
                ThemedControls.Button {
                    objectName: "setUpFinder"
                    readonly property bool web: view.session.finder === "web"
                    visible: !!view.session.searchSetup && (!view.session.searchSetup[web ? "web_search" : "file_search"] || view.hasSearchError)
                    text: web ? i18n("Set up web search…") : i18n("Set up file search…")
                    icon.name: "configure"
                    onClicked: view.setupFeature = web ? "web_search" : "file_search"
                }
                ThemedControls.Button {
                    objectName: "setUpLibrary"
                    visible: !!view.session.searchSetup && view.session.finder === "web" && !view.session.libraryReady
                    text: i18n("Set up the offline library…")
                    icon.name: "documentation"
                    onClicked: view.setupFeature = "library"
                }
            }

            Loader {
                anchors.fill: parent
                active: !!view.setupFeature && view.filesVisible
                visible: active
                sourceComponent: FinderSetup {
                    popup: view
                    feature: view.setupFeature
                    session: view.session
                    onDone: view.finishSearchSetup()
                    onDismissed: { view.setupFeature = ""; view.focusInput(); }
                }
            }

            FileResults {
                id: fileResults
                popup: view

                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: setupActions.visible ? setupActions.bottom : parent.top
                anchors.bottom: parent.bottom
                visible: view.filesVisible && !view.webStartVisible && !view.setupFeature
                session: view.session
                query: view.query
                selectedIndex: view.selectedIndex
                assistantIcon: view.assistantIcon
                useRobotMascot: view.useRobotMascot
                onResultActivated: hit => view.resultActivated(hit)
                onFileActionRequested: (hit, action) => view.fileActionRequested(hit, action)
                onAskRequested: text => view.askRequested(text)
            }

            WebStartPage {
                id: webStart
                popup: view
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: setupActions.visible ? setupActions.bottom : parent.top
                anchors.bottom: parent.bottom
                visible: view.webStartVisible && !view.setupFeature
                sites: view.session.webStartData.sites ?? []
                searches: view.session.webStartData.searches ?? []
                historyEnabled: view.session.webStartData.history_enabled ?? view.session.ui.search_history ?? false
                loading: view.session.webStartLoading
                problem: view.session.webStartProblem
                accent: view.accent
                nativeLook: view.nativeLook
                selectedIndex: view.webStartIndex
                onSitesChanged: view.webStartIndex = -1
                onSearchesChanged: view.webStartIndex = -1
                onSiteActivated: site => view.hitActivated(site.location)
                onSiteSearchRequested: host => {
                    view.setInput("site:" + host + " ");
                    view.focusInput();
                }
                onSiteActionRequested: (site, action) => view.session.changeWebSite(site.location, action)
                onSearchActivated: query => {
                    view.setInput(query);
                    view.focusInput();
                    view.session.rememberWebSearch(query);
                }
                onSettingsRequested: view.settingsRequested()
            }

            PopupScrollView {
                popup: view
                anchors.fill: parent
                visible: view.tasksVisible
                QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

                Flickable {
                    id: tasksFlick
                    acceptedButtons: Qt.NoButton
                    contentWidth: width
                    contentHeight: tasksPage.implicitHeight + view.inset * 2
                    flickableDirection: Flickable.VerticalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true

                    Connections {
                        target: view.Window.window
                        enabled: view.tasksVisible
                        function onActiveFocusItemChanged() {
                            const item = view.Window.window?.activeFocusItem;
                            let ancestor = item;
                            while (ancestor && ancestor !== tasksPage) ancestor = ancestor.parent;
                            if (!ancestor)
                                return;
                            const top = item.mapToItem(tasksFlick.contentItem, 0, 0).y;
                            if (top < tasksFlick.contentY)
                                tasksFlick.contentY = Math.max(0, top - view.inset);
                            else if (top + item.height > tasksFlick.contentY + tasksFlick.height)
                                tasksFlick.contentY = Math.min(tasksFlick.contentHeight - tasksFlick.height,
                                    top + item.height + view.inset - tasksFlick.height);
                        }
                    }

                    TasksView {
                        id: tasksPage
                        objectName: "assistantTasks"
                        visible: view.tasksVisible
                        session: view.session
                        accent: view.accent
                        x: view.inset
                        y: view.inset
                        width: tasksFlick.width - view.inset * 2
                        onDraftChanged: tasksFlick.contentY = 0
                    }
                }
            }

            PopupScrollView {  // the start screen's "Make a picture" (MakePicture.qml)
                popup: view
                anchors.fill: parent
                visible: view.picturesVisible
                QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

                Flickable {
                    acceptedButtons: Qt.NoButton
                    contentWidth: width
                    contentHeight: picturesPage.implicitHeight + view.inset * 2
                    flickableDirection: Flickable.VerticalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true

                    MakePicture {
                        id: picturesPage
                        objectName: "assistantPictures"
                        visible: view.picturesVisible
                        session: view.session
                        nativeLook: view.nativeLook
                        accent: view.accent
                        x: view.inset
                        y: view.inset
                        width: parent.width - view.inset * 2
                        onSetupRequested: { view.session.stopFinding(); view.openSetup("pictures"); }
                        sessionId: view.session.pictureSession
                        onSessionStarted: id => { view.session.pictureSession = id; view.session.refreshHistory(); }
                    }
                }
            }

            PopupScrollView {
                popup: view
                anchors.fill: parent
                visible: view.systemVisible
                QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

                Flickable {
                    id: systemFlick

                    acceptedButtons: Qt.NoButton
                    contentWidth: width
                    contentHeight: systemInfo.implicitHeight + view.inset * 2
                    flickableDirection: Flickable.VerticalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true

                    SystemInfoView {
                        accent: view.accent
                        id: systemInfo
                        onDetailSectionChanged: systemFlick.contentY = 0
                        onRevealCardRequested: card => {
                            const y = card.mapToItem(systemFlick.contentItem, 0, 0).y;
                            if (y < systemFlick.contentY)
                                systemFlick.contentY = y;
                            else if (y + card.height > systemFlick.contentY + systemFlick.height)
                                systemFlick.contentY = y + card.height - systemFlick.height;
                        }
                        x: view.inset
                        y: view.inset
                        width: parent.width - view.inset * 2
                        visible: view.systemVisible  // it reads the system only while shown
                        session: view.session
                    }
                }
            }

            PopupScrollView {
                popup: view
                anchors.fill: parent
                visible: view.articleVisible
                QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

                Flickable {

                    acceptedButtons: Qt.NoButton
                    id: articleFlick
                    contentWidth: width
                    // The page view scrolls itself and fills the body; the text view scrolls here.
                    contentHeight: articleView.webMode ? height : articleView.naturalHeight + view.inset * 2
                    interactive: !articleView.webMode
                    flickableDirection: Flickable.VerticalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true

                    // Each article opens at its top.
                    Connections {
                        target: view.session
                        function onArticleChanged() {
                            if (view.session.article && view.session.article.loading) {
                                articleFlick.contentY = 0;
                            }
                        }
                    }

                    ArticleView {
                        id: articleView
                        x: view.inset
                        y: view.inset
                        width: parent.width - view.inset * 2
                        height: webMode ? articleFlick.height - view.inset * 2 : implicitHeight
                        session: view.session
                        onLinkActivated: link => view.hitActivated(link)
                        onAskRequested: title => {
                            view.session.stopFinding();
                            view.setInput(i18n("About the %1 article “%2”: ", view.session.article?.shelf || i18n("offline library"), title));
                            view.focusInput();
                        }
                    }
                }
            }

            PopupScrollView {
                popup: view
                anchors.fill: parent
                visible: view.fixVisible
                QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

                Flickable {

                    acceptedButtons: Qt.NoButton
                    contentWidth: width
                    contentHeight: fixCard.naturalHeight + view.inset * 2
                    flickableDirection: Flickable.VerticalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true

                    SelectionFixCard {
                        accent: view.accent
                        id: fixCard
                        x: view.inset
                        y: view.inset
                        width: parent.width - view.inset * 2
                        session: view.session
                    }
                }
            }

            PopupScrollView {
                popup: view
                id: transcriptView
                anchors.fill: parent
                visible: view.conversationVisible && !view.helpVisible && !view.welcomeVisible && view.session.entries.count > 0
                // Keep the line width stable when the first overflowing line reveals the scrollbar.
                leftPadding: mirrored ? QQC2.ScrollBar.vertical.implicitWidth : 0
                rightPadding: mirrored ? 0 : QQC2.ScrollBar.vertical.implicitWidth
                QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

                Flickable {

                    acceptedButtons: Qt.NoButton
                    id: transcript

                    contentWidth: width
                    contentHeight: transcriptColumn.implicitHeight + view.inset * 2
                    flickableDirection: Flickable.VerticalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true

                    property bool followingEnd: true
                    readonly property real bottomY: originY + Math.max(0, contentHeight - height)

                    function followEnd() {
                        if (followingEnd && !moving && !transcriptView.QQC2.ScrollBar.vertical.pressed) {
                            contentY = bottomY;
                        }
                    }

                    // A wheel, drag or scrollbar movement can leave the bottom.
                    // Incoming text alone changes the extent, not the reader's intent.
                    onContentYChanged: followingEnd = contentY >= bottomY - 1
                    onContentHeightChanged: Qt.callLater(followEnd)
                    onHeightChanged: Qt.callLater(followEnd)
                    onMovementEnded: Qt.callLater(followEnd)

                    function resumeFollowing() {
                        followingEnd = true;
                        Qt.callLater(followEnd);
                    }
                    Connections {
                        target: view.session
                        function onConversationIdChanged() { transcript.resumeFollowing(); }
                        function onBusyChanged() {
                            if (view.session.busy) transcript.resumeFollowing();
                        }
                    }

                    Column {
                        id: transcriptColumn

                        x: view.inset
                        y: view.inset
                        width: transcript.width - view.inset * 2
                        spacing: Kirigami.Units.smallSpacing

                        Repeater {
                            model: view.session.entries

                            TranscriptEntry {
                                client: view.session
                                useRobotMascot: view.useRobotMascot
                                robotStyle: view.robotStyle
                                width: transcriptColumn.width
                                onLinkActivated: link => view.hitActivated(link)
                                choicesEnabled: !view.session.busy
                                onChoiceChosen: text => view.askRequested(text)
                                onApprovalAnswered: (approvalId, decision, remember) =>
                                    view.session.answerApproval(approvalId, decision, remember)
                                onSettingsRequested: view.settingsRequested()
                            }
                        }
                        Flow {
                            width: parent.width
                            visible: view.session.helpChat && !view.session.busy && view.session.hasTranscript
                            spacing: Kirigami.Units.smallSpacing
                            ThemedControls.Button {
                                text: i18n("Next step")
                                onClicked: view.askRequested(text)
                            }
                            ThemedControls.Button {
                                text: i18n("I don’t see that")
                                onClicked: {
                                    if (!view.inputText.trim()) view.setInput(text);
                                    view.session.captureForHelp();
                                    view.focusInput();
                                }
                            }
                            ThemedControls.Button {
                                text: i18n("Update screenshot")
                                icon.name: "camera-photo"
                                onClicked: { view.session.captureForHelp(); view.focusInput(); }
                            }
                        }
                    }
                }
            }

            HelpPreview {
                id: helpPreview
                popup: view
                anchors.fill: parent
                visible: view.conversationVisible && view.helpVisible
                session: view.session
                onFocusQuestion: view.focusInput()
            }

            Loader {
                active: view.firstRunWizardOpen && view.welcomeVisible
                anchors.fill: parent
                anchors.margins: view.inset
                sourceComponent: FirstRunSetup {
                    session: view.session
                    step: view.setupStep
                    wizardAccent: view.accent
                    nativeLook: view.nativeLook
                    onReturned: view.firstRunWizardOpen = false
                    onFinished: {
                        view.revisitingSetup = false;
                        view.firstRunWizardOpen = false;
                        view.session.refreshStatus();
                    }
                }
            }

            PopupScrollView {
                popup: view
                anchors.fill: parent
                visible: view.welcomeVisible && !view.firstRunWizardOpen

                contentItem: Flickable {
                    acceptedButtons: Qt.NoButton
                    id: welcomeArea
                    contentWidth: width
                    contentHeight: welcome.implicitHeight + Kirigami.Units.smallSpacing + view.inset
                    clip: true

                    AssistantWelcome {
                        id: welcome
                        needsModel: view.session.needsSetup && view.session.status !== "offline"
                        setupAvailable: view.setupAvailable
                        revisitingSetup: view.revisitingSetup
                        onSetupLeft: {
                            view.revisitingSetup = false;
                            view.focusInput();
                        }
                        firstRun: view.firstRunVisible
                        nativeLook: view.nativeLook
                        onThemeChosen: changes => {
                            const theme = changes.robot_mascot === false ? "wand" : changes.robot_style;
                            const sounds = {};
                            for (const event of Object.keys(view.session.ui.event_sounds || {}))
                                sounds[event] = {theme};
                            welcome.savingTheme = true;
                            welcome.themeError = "";
                            view.session.request("POST", "/ui", {changes: Object.assign({event_sounds: sounds}, changes)}, data => {
                                view.session.ui = data.ui;
                                welcome.savingTheme = false;
                            }, data => {
                                welcome.savingTheme = false;
                                welcome.themeError = data.error || i18n("Could not save the theme. Choose it again to retry.");
                            });
                        }
                        onSetupChosen: {
                            view.firstRunWizardOpen = true;
                            welcomeArea.contentY = 0;
                        }
                        locatingApplication: view.session.locatingApplication
                        x: view.inset
                        y: Kirigami.Units.smallSpacing
                        width: Math.max(1, welcomeArea.width - view.inset * 2)
                        assistantIcon: view.assistantIcon
                        robotStyle: view.robotStyle
                        accent: view.accent
                        animateGreeting: view.useRobotMascot && view.session.ui.mascot_animations !== false
                        helpWith: view.session.helpWith
                        helpWithIcon: view.session.helpWithIcon
                        onFindFilesChosen: {
                            view.session.startFinding("files");
                            view.setInput("");
                            view.focusInput();
                        }
                        buttons: firstRun ? [] : (view.session.ui.start_screen || ["files", "web", "help"])
                        onTasksChosen: view.session.showTasks()
                        onSystemInfoChosen: view.session.showSystemInfo()
                        onPicturesChosen: view.session.showPictures()
                        onWebSearchChosen: {
                            view.session.startFinding("web");
                            view.setInput("");
                            view.focusInput();
                        }
                        onHelpChosen: {
                            view.session.captureForHelp();
                            view.focusInput();
                        }
                    }
                }
            }
        }
    }
}

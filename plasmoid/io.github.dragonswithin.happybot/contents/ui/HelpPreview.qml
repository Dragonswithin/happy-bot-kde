// SPDX-License-Identifier: MIT
pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC3

/**
 * The "Help with …" screen above the question field (ResultsView.qml shows it
 * while `session.helpDraft` is set): the screenshot AssistantSession.qml
 * `captureForHelp` took (HelpScreenshotView.qml), tools to retake, point at,
 * crop, undo and zoom it (`session.editHelp`), and whether to include the
 * screenshot with the question. A note says what sets a Help chat apart:
 * every answer comes one step at a time (AssistantSession.qml `ask`), and the
 * window's details go with each question as the user's settings allow.
 *
 * The daemon's capture reply says which AIs may see the picture (`models`)
 * and which can see pictures at all (`visionModels`). While none that may
 * see it would answer (`session.helpScreenshotShareable`), the include
 * checkbox is unchecked and greyed out and a one-line warning says why; the
 * screenshot stays a local reference and is not sent. `focusQuestion` hands
 * the question field back to ResultsView.qml.
 */
ColumnLayout {
    id: preview
    property var popup: null

    required property var session
    readonly property var draft: session.helpDraft
    readonly property bool hasImage: !!draft?.id
    readonly property bool canShare: session.helpScreenshotShareable
    readonly property bool selecting: session.helpAction === "point" || session.helpAction === "crop"
    readonly property bool working: session.helpAction === "applying"
    signal focusQuestion()
    spacing: Kirigami.Units.smallSpacing

    HelpScreenshotView {
        accent: preview.popup?.accent ?? Kirigami.Theme.highlightColor
        id: screenshot
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        visible: preview.hasImage || preview.session.capturing
        source: preview.draft?.url || ""
        action: preview.session.helpAction
        busy: preview.session.capturing || preview.working
        onEditRequested: (action, coordinates) => preview.session.editHelp(action, coordinates)
    }

    // On short windows the tools can scroll independently of the picture.
    PopupScrollView {
        popup: preview.popup
        Layout.fillWidth: true
        Layout.fillHeight: !screenshot.visible
        Layout.minimumHeight: 0
        Layout.preferredHeight: screenshot.visible ? Math.min(toolsArea.contentHeight, preview.height * 0.43)
                                                   : toolsArea.contentHeight
        QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff
        Flickable {
            acceptedButtons: Qt.NoButton
            id: toolsArea
            contentWidth: width
            contentHeight: controls.implicitHeight + 2 * Kirigami.Units.smallSpacing
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            ColumnLayout {
                id: controls
                x: Kirigami.Units.smallSpacing
                y: Kirigami.Units.smallSpacing
                width: Math.max(1, toolsArea.width - 2 * x)
                spacing: Kirigami.Units.smallSpacing
                Flow {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.smallSpacing
                    visible: !!preview.draft
                    component EditButton: ThemedControls.ToolButton {
                        enabled: !preview.working
                        // From the preview's width, not `controls.width`: the tools' scroll bar narrows that,
                        // which switched to icons, which fit without the scroll bar, which widened it again:
                        // a loop that hung the window at some heights.
                        display: preview.width - 2 * Kirigami.Units.smallSpacing < Kirigami.Units.gridUnit * 29
                            ? QQC2.AbstractButton.IconOnly : QQC2.AbstractButton.TextBesideIcon
                        AssistantToolTip {
                            nativeLook: preview.popup?.nativeLook ?? false
                            accent: preview.popup?.accent ?? Kirigami.Theme.highlightColor
                            text: parent.text
                            visible: parent.hovered
                        }
                    }
                    EditButton {
                        text: i18n("Retake")
                        icon.name: "camera-photo"
                        visible: !preview.session.capturing
                        enabled: !preview.session.locatingApplication && !preview.working
                        onClicked: { preview.session.captureForHelp(); preview.focusQuestion(); }
                    }
                    EditButton {
                        text: i18n("Point")
                        icon.name: "draw-ellipse"
                        visible: preview.hasImage
                        checkable: true
                        checked: preview.session.helpAction === "point"
                        onClicked: preview.session.helpAction = checked ? "point" : ""
                    }
                    EditButton {
                        text: i18n("Crop")
                        icon.name: "transform-crop"
                        visible: preview.hasImage
                        checkable: true
                        checked: preview.session.helpAction === "crop"
                        onClicked: preview.session.helpAction = checked ? "crop" : ""
                    }
                    EditButton {
                        text: i18n("Undo edit")
                        icon.name: "edit-undo"
                        visible: !!preview.draft?.previous
                        onClicked: {
                            preview.session.resetHelpEditor();
                            preview.session.helpDraft = preview.draft.previous;
                        }
                    }
                    ThemedControls.ToolButton {
                        text: i18n("Zoom out")
                        icon.name: "zoom-out"
                        display: QQC2.AbstractButton.IconOnly
                        visible: preview.hasImage
                        enabled: screenshot.zoom > 1
                        AssistantToolTip {
                            nativeLook: preview.popup?.nativeLook ?? false
                            accent: preview.popup?.accent ?? Kirigami.Theme.highlightColor
                            text: parent.text
                            visible: parent.hovered
                        }
                        onClicked: screenshot.zoomAt(1 / 1.3, screenshot.width / 2, screenshot.height / 2)
                    }
                    ThemedControls.ToolButton {
                        text: i18n("Zoom in")
                        icon.name: "zoom-in"
                        display: QQC2.AbstractButton.IconOnly
                        visible: preview.hasImage
                        enabled: screenshot.zoom < screenshot.maximumZoom
                        AssistantToolTip {
                            nativeLook: preview.popup?.nativeLook ?? false
                            accent: preview.popup?.accent ?? Kirigami.Theme.highlightColor
                            text: parent.text
                            visible: parent.hovered
                        }
                        onClicked: screenshot.zoomAt(1.3, screenshot.width / 2, screenshot.height / 2)
                    }
                    ThemedControls.ToolButton {
                        id: fitButton
                        text: i18n("Fit")
                        visible: preview.hasImage
                        Accessible.name: i18n("Fit screenshot to window")
                        AssistantToolTip {
                            nativeLook: preview.popup?.nativeLook ?? false
                            accent: preview.popup?.accent ?? Kirigami.Theme.highlightColor
                            text: i18n("Fit the entire screenshot. Scroll over the picture to zoom.")
                            visible: parent.hovered
                        }
                        onClicked: screenshot.fit()
                    }
                    PC3.Label {
                        width: Math.min(implicitWidth, controls.width)
                        height: Math.max(implicitHeight, fitButton.height)
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.Wrap
                        visible: text.length > 0
                        text: {
                            if (!preview.draft) return "";
                            if (preview.draft.loading) return i18n("Taking a screenshot…");
                            if (preview.session.helpAction === "point") return i18n("Click the part you mean to circle it.");
                            if (preview.session.helpAction === "crop") return i18n("Drag across the part you want to keep.");
                            if (preview.session.helpEditProblem) return preview.session.helpEditProblem;
                            if (preview.draft.problem) return preview.draft.problem;
                            if (screenshot.imageStatus === Image.Error) return i18n("The screenshot preview couldn’t be opened.");
                            return i18n("Scroll to zoom. Drag to pan.");
                        }
                    }
                }
                // What sets a Help chat apart from a normal one (AssistantSession.qml `ask`: `walkthrough`
                // and `full_context`, which src/happy_bot/app_context.py shares as the user allows).
                RowLayout {
                    objectName: "helpChatNote"
                    Layout.fillWidth: true
                    visible: !!preview.draft
                    spacing: Kirigami.Units.smallSpacing
                    Kirigami.Icon {
                        source: "help-hint"
                        Layout.alignment: Qt.AlignTop
                        Layout.preferredWidth: Kirigami.Units.iconSizes.small
                        Layout.preferredHeight: Kirigami.Units.iconSizes.small
                    }
                    PC3.Label {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        opacity: 0.8
                        text: i18n("Help chat: Happy Bot answers one step at a time and waits for you before the next. It also tells the AI about this window (its controls, selected text and open file), as your Behaviour settings allow.")
                    }
                }
                Flow {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.largeSpacing
                    visible: !!preview.draft && !preview.session.capturing
                    // Unchecked and greyed out while no AI that may see it would answer; the user's
                    // choice (`includeHelpScreenshot`) returns once one would.
                    SetupCheckBox {
                        text: i18n("Include screenshot with this request")
                        visible: preview.hasImage
                        enabled: preview.canShare
                        checked: preview.canShare && preview.session.includeHelpScreenshot
                        onToggled: {
                            preview.session.includeHelpScreenshot = checked;
                            if (!checked && preview.selecting) preview.session.helpAction = "";
                        }
                    }
                    RowLayout {
                        objectName: "helpScreenshotWarning"
                        visible: preview.hasImage && !preview.canShare
                        spacing: Kirigami.Units.smallSpacing
                        height: Math.max(implicitHeight, fitButton.height)
                        Kirigami.Icon {
                            source: "dialog-warning"
                            Layout.preferredWidth: Kirigami.Units.iconSizes.small
                            Layout.preferredHeight: Kirigami.Units.iconSizes.small
                        }
                        PC3.Label {
                            text: (preview.draft?.visionModels || []).length
                                ? i18n("Screenshots can’t be sent with your current AI settings.")
                                : i18n("None of your AI models can see pictures.")
                        }
                    }
                }
            }
        }
    }
}

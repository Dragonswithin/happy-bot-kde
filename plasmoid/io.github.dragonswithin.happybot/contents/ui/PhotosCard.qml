/* SPDX-License-Identifier: MIT */
pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

/**
 * The photos a chat answer found (the `search_photos` tool,
 * src/happy_bot/tools/photo_search.py), under the tool's step in the
 * conversation (TranscriptEntry.qml): their thumbnails in rows, each with its
 * date and place as a tooltip. A photo from the user's Immich (`immich_url`)
 * opens in Immich's web page, and its menu (right-click, or press and hold) adds "Open file" and
 * "Show in folder" when Immich keeps the file on this computer (`location`);
 * its thumbnail came with the daemon's result card (a `data:` image). A photo
 * from Happy Bot's own photo search is a file here: it opens as one, and its
 * thumbnail is a local file (the cached thumbnail or the photo, decoded small).
 * The same card shows the wizard's sample photos (PhotoSetup.qml).
 */
Flow {
    id: card
    required property var photos  // [{id, title, taken, place, thumbnail, immich_url, location, video}]
    property bool nativeLook: false
    property color accent: Kirigami.Theme.highlightColor
    spacing: Kirigami.Units.smallSpacing

    function when(photo) {
        const taken = photo.taken ? new Date(photo.taken.substring(0, 10) + "T12:00:00").toLocaleDateString(Qt.locale(), Locale.ShortFormat) : "";
        return [taken, photo.place, photo.title].filter(part => !!part).join(" · ");
    }
    function open(photo) {
        Qt.openUrlExternally(photo.immich_url || "file://" + encodeURI(photo.location));
    }
    function folderOf(path) {
        return "file://" + encodeURI(path.substring(0, path.lastIndexOf("/")) || "/");
    }

    Repeater {
        model: card.photos
        QQC2.ItemDelegate {  // a bespoke tile: its own background follows the accent
            id: tile
            required property var modelData
            required property int index
            objectName: "photoTile-" + index
            width: Kirigami.Units.gridUnit * 5
            height: width
            hoverEnabled: true
            Accessible.name: card.when(modelData)
            onClicked: card.open(modelData)
            onPressAndHold: menu.popup()  // for a finger (roadmap Phase 27); not also a click
            TapHandler {
                acceptedButtons: Qt.RightButton
                onTapped: menu.popup()
            }
            contentItem: Item {
                Image {
                    id: picture
                    anchors.fill: parent
                    source: tile.modelData.thumbnail || ""
                    sourceSize.width: tile.width * 2
                    sourceSize.height: tile.height * 2
                    fillMode: Image.PreserveAspectCrop
                    asynchronous: true
                }
                Kirigami.Icon {
                    visible: picture.status !== Image.Ready
                    anchors.centerIn: parent
                    source: tile.modelData.video ? "video-x-generic" : "image-x-generic"
                    width: Kirigami.Units.iconSizes.large
                    height: width
                }
                Kirigami.Icon {
                    visible: !!tile.modelData.video
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: Kirigami.Units.smallSpacing
                    source: "media-playback-start"
                    width: Kirigami.Units.iconSizes.small
                    height: width
                }
            }
            background: Rectangle {
                radius: Kirigami.Units.cornerRadius
                color: "transparent"
                border.width: tile.hovered || tile.visualFocus ? 2 : 0
                border.color: card.nativeLook ? Kirigami.Theme.highlightColor : card.accent
            }
            AssistantToolTip {
                nativeLook: card.nativeLook
                accent: card.accent
                text: card.when(tile.modelData)
                visible: tile.hovered || tile.visualFocus
            }
            AssistantMenu {
                id: menu
                nativeLook: card.nativeLook
                accent: card.accent
                ThemedControls.MenuItem {
                    objectName: "photoOpenInImmich"
                    visible: !!tile.modelData.immich_url
                    text: i18n("Open in Immich")
                    icon.name: "internet-web-browser"
                    onTriggered: Qt.openUrlExternally(tile.modelData.immich_url)
                }
                ThemedControls.MenuItem {
                    objectName: "photoOpenFile"
                    text: i18n("Open file")
                    icon.name: "document-open"
                    enabled: !!tile.modelData.location
                    onTriggered: Qt.openUrlExternally("file://" + encodeURI(tile.modelData.location))
                }
                ThemedControls.MenuItem {
                    text: i18n("Show in folder")
                    icon.name: "document-open-folder"
                    enabled: !!tile.modelData.location
                    onTriggered: Qt.openUrlExternally(card.folderOf(tile.modelData.location))
                }
            }
        }
    }
}

/*
    SPDX-License-Identifier: MIT
*/
pragma ComponentBehavior: Bound
import QtQuick
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as Plasma

// Keep Plasma's closed control, keyboard navigation and popup. The popup has
// its own visual parent, so its options take their theme from the picker.
Plasma.ComboBox {
    id: picker
    readonly property var inheritedTheme: Look.controlTheme(parent, Kirigami.Theme.highlightColor)
    property bool nativeLook: inheritedTheme.nativeLook
    property color accent: inheritedTheme.accent

    implicitWidth: Math.max(Kirigami.Units.gridUnit * 4,
                            labelMetrics.advanceWidth + leftPadding + rightPadding)
    implicitHeight: Math.max(labelMetrics.height, implicitIndicatorHeight) + topPadding + bottomPadding
    TextMetrics { id: labelMetrics; text: picker.displayText; font: picker.font }
    popup.implicitHeight: Math.min(popup.contentItem.implicitHeight + popup.topPadding + popup.bottomPadding,
                                   Kirigami.Units.gridUnit * 12)

    ThemedControls.Plate {
        control: picker
        themeOwner: picker
        highlighted: picker.hovered || picker.down
    }

    delegate: ThemedControls.ItemDelegate {
        required property int index
        themeOwner: picker
        width: ListView.view.width
        text: picker.textAt(index)
        highlighted: picker.highlightedIndex === index
    }

    PopupControlBackground {
        parent: picker.popup.background
        anchors.fill: parent
        visible: !picker.nativeLook
        accent: picker.accent
        raised: true
    }
}

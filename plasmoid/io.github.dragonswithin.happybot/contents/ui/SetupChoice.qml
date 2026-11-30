// SPDX-License-Identifier: MIT
pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

QQC2.AbstractButton {
    id: choice
    required property string symbol
    required property color accent
    required property bool nativeLook
    property string hint: ""
    Layout.fillWidth: true
    Layout.minimumWidth: 0
    hoverEnabled: true
    padding: Kirigami.Units.largeSpacing * 1.5
    Accessible.description: hint
    background: PopupControlBackground {
        nativeLook: choice.nativeLook
        accent: choice.accent
        emphasized: choice.visualFocus
        highlighted: choice.hovered || choice.down
    }
    contentItem: RowLayout {
        spacing: Kirigami.Units.largeSpacing
        Rectangle {
            implicitWidth: Kirigami.Units.iconSizes.medium
            implicitHeight: implicitWidth
            radius: width / 2
            color: Qt.alpha(choice.accent, 0.20)
            Kirigami.Icon {
                anchors.centerIn: parent
                width: parent.width * 0.62
                height: width
                source: choice.symbol
                isMask: true
                color: Qt.tint(Kirigami.Theme.textColor, Qt.alpha(choice.accent, 0.4))
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                font.weight: Font.DemiBold
                text: choice.text
            }
            QQC2.Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: choice.hint.length > 0
                text: choice.hint
                font: Kirigami.Theme.smallFont
            }
        }
        Kirigami.Icon {
            source: "go-next-symbolic"
            implicitWidth: Kirigami.Units.iconSizes.small
            implicitHeight: implicitWidth
            opacity: 0.65
        }
    }
}

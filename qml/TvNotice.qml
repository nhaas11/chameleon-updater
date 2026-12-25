// "Updates available" in a corner of the TV (Plasma Bigscreen). It never takes the remote's focus and fades
// out by itself. TvNoticeLayer.qml puts the same window above everything through layer-shell.
import QtQuick
import QtQuick.Window
import org.kde.kirigami as Kirigami

Window {
    id: root

    property string heading: ""
    property string message: ""
    property int showTime: 12000
    signal finished()

    // sizes follow the screen, so the notice reads the same on a 1080p and a 4K TV
    readonly property real unit: Math.max(12, Screen.height / 54)
    readonly property real gap: Math.round(unit * 2)

    function present() {
        card.opacity = 0;
        visible = true;
        fadeIn.restart();
        stay.restart();
    }

    width: Math.round(Math.min(Screen.width * 0.4, unit * 30)) + gap
    height: card.implicitHeight + gap
    // without layer-shell: the top right corner of the screen
    x: Screen.virtualX + Screen.width - width
    y: Screen.virtualY
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus | Qt.Tool
    visible: false
    title: heading

    Rectangle {
        id: card
        x: 0
        y: root.gap
        width: root.width - root.gap
        implicitHeight: content.implicitHeight + root.unit * 2
        radius: root.unit * 0.8
        color: Qt.rgba(0.08, 0.09, 0.11, 0.96)
        border.color: Qt.rgba(1, 1, 1, 0.14)
        border.width: Math.max(1, Math.round(root.unit / 12))
        opacity: 0

        Row {
            id: content
            x: root.unit
            y: root.unit
            width: parent.width - 2 * root.unit
            spacing: root.unit

            Kirigami.Icon {
                id: icon
                source: "tumbleweed-updater"
                fallback: "system-software-update"
                width: root.unit * 3
                height: width
                anchors.verticalCenter: parent.verticalCenter
            }

            Column {
                width: content.width - icon.width - content.spacing
                spacing: root.unit * 0.3
                anchors.verticalCenter: parent.verticalCenter

                Text {
                    width: parent.width
                    text: root.heading
                    color: "white"
                    font.pixelSize: Math.round(root.unit * 1.35)
                    font.bold: true
                    wrapMode: Text.Wrap
                }
                Text {
                    width: parent.width
                    text: root.message
                    color: Qt.rgba(1, 1, 1, 0.85)
                    font.pixelSize: Math.round(root.unit)
                    wrapMode: Text.Wrap
                }
            }
        }

        NumberAnimation { id: fadeIn; target: card; property: "opacity"; to: 1; duration: 400; easing.type: Easing.OutCubic }
        NumberAnimation {
            id: fadeOut
            target: card; property: "opacity"; to: 0; duration: 600; easing.type: Easing.InCubic
            onFinished: {
                root.visible = false;
                root.finished();
            }
        }
    }

    Timer {
        id: stay
        interval: root.showTime
        onTriggered: fadeOut.restart()
    }
}

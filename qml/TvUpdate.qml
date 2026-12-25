// "Update Now" on the TV (Plasma Bigscreen): one full-screen page for the remote. Arrows move between the
// buttons, OK presses one, Back closes the page (not while updates are being installed).
import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import QtQuick.Window
import org.kde.kirigami as Kirigami

Window {
    id: root

    required property var backend
    readonly property real unit: Math.max(12, height / 54)     // 20 px on a 1080p TV
    readonly property string state: backend.state

    title: qsTr("Update Now")
    color: "#0d1117"
    visibility: Window.FullScreen
    width: 1920
    height: 1080

    // the buttons for each state: [id, text]; the first one has the focus
    readonly property var buttons: ({
        "checking": [],
        "ready": [["update", qsTr("Update now")], ["close", qsTr("Not now")]],
        "none": [["close", qsTr("Close")]],
        "updating": [],
        "done": [["close", qsTr("Close")]],
        "restart": [["restart", qsTr("Restart now")], ["close", qsTr("Later")]],
        "space": [["room", qsTr("Make room and try again")], ["close", qsTr("Close")]],
        "licenses": [["licenses", qsTr("Accept and continue")], ["close", qsTr("Close")]],
        "problem": [["updater", qsTr("Open Chameleon Updater")], ["close", qsTr("Close")]],
        "failed": [["check", qsTr("Try again")], ["close", qsTr("Close")]]
    })[state] ?? [["close", qsTr("Close")]]

    function press(id) {
        switch (id) {
        case "update": backend.updateNow(); break;
        case "room": backend.retryWithRoom(); break;
        case "licenses": backend.acceptLicenses(); break;
        case "restart": backend.restart(); break;
        case "updater": backend.openUpdater(); break;
        case "check": backend.check(); break;
        default: backend.close();
        }
    }

    onButtonsChanged: Qt.callLater(() => { if (buttonRepeater.count > 0) buttonRepeater.itemAt(0).forceActiveFocus(); })
    Component.onCompleted: buttonsChanged()

    Item {
        anchors.fill: parent
        focus: true
        Keys.onPressed: event => {
            if ((event.key === Qt.Key_Back || event.key === Qt.Key_Escape) && root.state !== "updating"
                    && root.state !== "checking") {
                root.backend.close();
                event.accepted = true;
            }
        }

        ColumnLayout {
            anchors.centerIn: parent
            width: Math.min(parent.width - root.unit * 8, root.unit * 56)
            spacing: root.unit * 1.5

            Kirigami.Icon {
                Layout.alignment: Qt.AlignHCenter
                source: root.state === "none" || root.state === "done" ? "update-none"
                      : root.state === "space" || root.state === "licenses" || root.state === "problem"
                        || root.state === "failed" ? "dialog-warning" : "tumbleweed-updater"
                fallback: "system-software-update"
                implicitWidth: root.unit * 6
                implicitHeight: implicitWidth
            }

            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: root.backend.heading
                color: "white"
                font.pixelSize: Math.round(root.unit * 2.2)
                font.bold: true
                wrapMode: Text.Wrap
            }

            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: root.backend.message
                color: Qt.rgba(1, 1, 1, 0.85)
                font.pixelSize: Math.round(root.unit * 1.2)
                wrapMode: Text.Wrap
                visible: text.length > 0
            }

            Controls.BusyIndicator {
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: root.unit * 4
                implicitHeight: implicitWidth
                running: visible
                visible: root.state === "checking" || (root.state === "updating" && root.backend.progress < 0)
            }

            // the progress bar: own drawing, so it is big enough to see from the sofa
            Rectangle {
                Layout.fillWidth: true
                Layout.topMargin: root.unit
                implicitHeight: Math.round(root.unit * 0.8)
                radius: height / 2
                color: Qt.rgba(1, 1, 1, 0.15)
                visible: root.state === "updating" && root.backend.progress >= 0
                Rectangle {
                    width: parent.width * Math.max(0, Math.min(1, root.backend.progress))
                    height: parent.height
                    radius: parent.radius
                    color: "#3daee9"
                    Behavior on width { NumberAnimation { duration: 300 } }
                }
            }

            Text {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                text: root.backend.detail
                color: Qt.rgba(1, 1, 1, 0.6)
                font.pixelSize: Math.round(root.unit)
                elide: Text.ElideMiddle
                visible: text.length > 0
            }

            Row {
                id: buttonRow
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: root.unit
                spacing: root.unit * 1.5

                Repeater {
                    id: buttonRepeater
                    model: root.buttons
                    delegate: Controls.Button {
                        id: button
                        required property var modelData
                        required property int index
                        text: modelData[1]
                        font.pixelSize: Math.round(root.unit * 1.3)
                        padding: root.unit
                        leftPadding: root.unit * 2
                        rightPadding: root.unit * 2
                        KeyNavigation.left: index > 0 ? buttonRepeater.itemAt(index - 1) : null
                        KeyNavigation.right: index < root.buttons.length - 1 ? buttonRepeater.itemAt(index + 1) : null
                        Keys.onReturnPressed: clicked()
                        Keys.onEnterPressed: clicked()
                        onClicked: root.press(modelData[0])

                        background: Rectangle {
                            radius: root.unit * 0.6
                            color: button.activeFocus ? "#3daee9" : Qt.rgba(1, 1, 1, 0.12)
                            border.width: button.activeFocus ? Math.max(2, Math.round(root.unit / 6)) : 0
                            border.color: "white"
                        }
                        contentItem: Text {
                            text: button.text
                            font: button.font
                            color: "white"
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }
                }
            }
        }
    }
}

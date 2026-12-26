// Chameleon Updater's window: Kirigami and Kirigami Addons (FormCard).
// Everything it shows and does comes from the Python side (the "backend" object, Updater).
import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.kirigamiaddons.formcard as FormCard

Kirigami.ApplicationWindow {
    id: root

    required property var backend
    readonly property var repos: backend.repositories
    readonly property var keys: backend.signingKeys
    readonly property var space: backend.diskSpace

    title: backend.appName + " " + backend.version
    visible: false          // shown by the Python side: it may start in the system tray
    width: Kirigami.Units.gridUnit * 50
    height: Kirigami.Units.gridUnit * 38
    minimumWidth: Kirigami.Units.gridUnit * 34
    minimumHeight: Kirigami.Units.gridUnit * 26

    // Rounder cards than Kirigami's default, as in the other Chameleon apps
    readonly property real cardRadius: Kirigami.Units.cornerRadius * 2.5
    // Ticked rows in the lists, by alias or key package; reassigned (not changed in place) so bindings notice
    property var repoPicks: ({})
    property var keyPicks: ({})
    readonly property var pickedRepos: repos.rows.filter(r => repoPicks[r.alias] === true)
    readonly property var pickedKeys: keys.rows.filter(k => keyPicks[k.package] === true)

    function pick(picks, key, on) {
        const copy = Object.assign({}, picks);
        copy[key] = on;
        return copy;
    }

    function showMessage(text, kind) {
        banner.text = text;
        banner.type = kind === "positive" ? Kirigami.MessageType.Positive
                    : kind === "error" ? Kirigami.MessageType.Error
                    : kind === "warning" ? Kirigami.MessageType.Warning
                    : Kirigami.MessageType.Information;
        banner.visible = true;
    }

    pageStack.globalToolBar.style: Kirigami.ApplicationHeaderStyle.ToolBar
    pageStack.initialPage: mainPage

    onClosing: close => close.accepted = backend.closing()

    Connections {
        target: root.backend
        function onNotice(text, kind) { root.showMessage(text, kind); }
        function onOutputAppended(text) {
            details.insert(details.length, text);
            details.cursorPosition = details.length;
        }
        function onOutputReplaced(text) {
            details.text = text;
            details.cursorPosition = details.length;
        }
        function onAskRequested(question) { askDialog.ask(question); }
        function onShowTab(index) { tabs.currentIndex = index; }
        function onShowPage(name) {
            if (name === "space")
                root.openSpace();
        }
        function onLeavePages() { root.pageStack.layers.clear(); }
    }

    function openPreferences() {
        pageStack.layers.push(preferencesPage);
    }

    function openSpace() {
        if (backend.openSpace())
            pageStack.layers.push(spacePage);
    }

    // A card like FormCard's, for content that fills the height
    component Card: Rectangle {
        Kirigami.Theme.colorSet: Kirigami.Theme.View
        Kirigami.Theme.inherit: false
        color: Kirigami.Theme.backgroundColor
        radius: root.cardRadius
        border.color: Kirigami.ColorUtils.linearInterpolation(Kirigami.Theme.backgroundColor, Kirigami.Theme.textColor, 0.15)
    }

    // One fact in the status card: a heading over its value
    component Fact: ColumnLayout {
        property string heading
        property string value
        property color valueColor: Kirigami.Theme.textColor
        spacing: 0
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        Layout.alignment: Qt.AlignTop
        Controls.Label {
            text: parent.heading
            font.weight: Font.DemiBold
        }
        Controls.Label {
            Layout.fillWidth: true
            text: parent.value
            color: parent.valueColor
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
    }

    Kirigami.Page {
        id: mainPage

        title: root.backend.appName
        padding: 0

        actions: [
            // ----- Updates -----
            Kirigami.Action {
                text: qsTr("Check for Updates")
                icon.name: "view-refresh"
                visible: tabs.currentIndex === 0
                enabled: root.backend.idle
                onTriggered: root.backend.check_updates()
            },
            Kirigami.Action {
                text: qsTr("Refresh Repositories")
                icon.name: "download"
                tooltip: qsTr("Download the repositories' package lists again (asks for your password)")
                visible: tabs.currentIndex === 0
                enabled: root.backend.idle
                onTriggered: root.backend.refreshRepositories()
            },
            Kirigami.Action {
                text: qsTr("Cancel")
                icon.name: "process-stop"
                visible: root.backend.canCancel
                onTriggered: root.backend.cancelProcess()
            },
            // ----- Repositories -----
            Kirigami.Action {
                text: qsTr("Add…")
                icon.name: "list-add"
                visible: tabs.currentIndex === 1
                enabled: root.backend.idle && root.repos.loaded
                onTriggered: repoAddDialog.start()
            },
            Kirigami.Action {
                text: qsTr("Remove…")
                icon.name: "list-remove"
                visible: tabs.currentIndex === 1
                enabled: root.backend.idle && root.pickedRepos.length > 0
                onTriggered: root.repos.remove(root.pickedRepos.map(r => r.alias))
            },
            Kirigami.Action {
                text: qsTr("Refresh Selected")
                icon.name: "download"
                tooltip: qsTr("Download the selected repositories' package lists again")
                visible: tabs.currentIndex === 1
                enabled: root.backend.idle && root.pickedRepos.length > 0 && root.pickedRepos.every(r => r.enabled)
                onTriggered: root.repos.refresh(root.pickedRepos.map(r => r.alias))
            },
            Kirigami.Action {
                text: qsTr("Switch Packages to It…")
                icon.name: "exchange-positions"
                tooltip: qsTr("Replace installed packages with this repository's versions (zypper dup --from … --allow-vendor-change), as Packman needs")
                visible: tabs.currentIndex === 1
                enabled: root.backend.idle && root.pickedRepos.length === 1 && root.pickedRepos[0].enabled
                onTriggered: root.repos.switchTo(root.pickedRepos[0].alias)
            },
            // ----- Signing Keys -----
            Kirigami.Action {
                text: qsTr("Import from File…")
                icon.name: "document-import"
                visible: tabs.currentIndex === 2
                enabled: root.backend.idle
                onTriggered: root.keys.importFile()
            },
            Kirigami.Action {
                text: qsTr("Import from Web Address…")
                icon.name: "internet-services"
                visible: tabs.currentIndex === 2
                enabled: root.backend.idle
                onTriggered: keyUrlDialog.open()
            },
            Kirigami.Action {
                text: qsTr("Remove…")
                icon.name: "list-remove"
                visible: tabs.currentIndex === 2
                enabled: root.backend.idle && root.pickedKeys.length > 0
                onTriggered: root.keys.remove(root.pickedKeys.map(k => k.package))
            },
            Kirigami.Action {
                text: qsTr("Reload List")
                icon.name: "view-refresh"
                displayHint: Kirigami.DisplayHint.IconOnly
                visible: tabs.currentIndex !== 0
                enabled: root.backend.idle
                onTriggered: tabs.currentIndex === 1 ? root.repos.load() : root.keys.load()
            },
            // ----- always, in the menu -----
            Kirigami.Action {
                text: qsTr("Preferences…")
                icon.name: "configure"
                displayHint: Kirigami.DisplayHint.AlwaysHide
                enabled: root.backend.idle
                shortcut: StandardKey.Preferences
                onTriggered: root.openPreferences()
            },
            Kirigami.Action {
                text: qsTr("Disk Space & Snapshots…")
                icon.name: "drive-harddisk"
                displayHint: Kirigami.DisplayHint.AlwaysHide
                enabled: root.backend.idle
                onTriggered: root.openSpace()
            },
            Kirigami.Action {
                text: qsTr("Change Log")
                icon.name: "view-list-text"
                displayHint: Kirigami.DisplayHint.AlwaysHide
                onTriggered: root.pageStack.layers.push(changelogPage)
            }
        ]

        header: ColumnLayout {
            spacing: 0

            Kirigami.InlineMessage {
                id: banner
                Layout.fillWidth: true
                position: Kirigami.InlineMessage.Position.Header
                showCloseButton: true
                visible: false
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Kirigami.Units.largeSpacing

                Controls.TabBar {
                    id: tabs
                    objectName: "tabs"
                    Layout.fillWidth: true
                    Controls.TabButton { text: qsTr("Updates"); icon.name: "system-software-update" }
                    Controls.TabButton { text: qsTr("Repositories"); icon.name: "repository" }
                    Controls.TabButton { text: qsTr("Signing Keys"); icon.name: "password-copy" }
                    onCurrentIndexChanged: {
                        if (currentIndex === 1 && !root.repos.loaded && root.backend.idle)
                            root.repos.load();
                        if (currentIndex === 2 && !root.keys.loaded && root.backend.idle)
                            root.keys.load();
                    }
                }

                // How things stand: READY, CHECKING, COMPLETE, ATTENTION…
                Rectangle {
                    Layout.rightMargin: Kirigami.Units.largeSpacing
                    implicitWidth: badge.implicitWidth + Kirigami.Units.largeSpacing * 2
                    implicitHeight: badge.implicitHeight + Kirigami.Units.smallSpacing * 2
                    radius: height / 2
                    color: root.backend.statusKind === "attention" ? Kirigami.Theme.negativeBackgroundColor
                         : root.backend.statusKind === "busy" ? Kirigami.Theme.neutralBackgroundColor
                         : Kirigami.Theme.positiveBackgroundColor
                    Controls.Label {
                        id: badge
                        anchors.centerIn: parent
                        text: root.backend.statusText
                        font.weight: Font.Bold
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                        color: root.backend.statusKind === "attention" ? Kirigami.Theme.negativeTextColor
                             : root.backend.statusKind === "busy" ? Kirigami.Theme.neutralTextColor
                             : Kirigami.Theme.positiveTextColor
                    }
                }
            }

            Controls.ProgressBar {
                Layout.fillWidth: true
                Layout.preferredHeight: Kirigami.Units.smallSpacing
                indeterminate: true
                visible: root.backend.busyNow
            }
        }

        StackLayout {
            anchors.fill: parent
            anchors.margins: Kirigami.Units.largeSpacing
            currentIndex: tabs.currentIndex

            // ===== Updates: a small status card, the two install buttons, and the details filling the rest
            ColumnLayout {
                spacing: Kirigami.Units.largeSpacing

                Card {
                    Layout.fillWidth: true
                    implicitHeight: facts.implicitHeight + Kirigami.Units.largeSpacing * 2

                    RowLayout {
                        id: facts
                        anchors.fill: parent
                        anchors.margins: Kirigami.Units.largeSpacing
                        spacing: Kirigami.Units.largeSpacing * 2

                        Fact {
                            heading: qsTr("System")
                            value: root.backend.systemName + " " + root.backend.systemVersion
                        }
                        Fact {
                            heading: qsTr("Last checked")
                            value: root.backend.lastChecked
                        }
                        ColumnLayout {
                            spacing: 0
                            Layout.fillWidth: true
                            Layout.preferredWidth: 1
                            Layout.alignment: Qt.AlignTop
                            Fact {
                                heading: qsTr("Updates")
                                value: root.backend.updatesText
                            }
                            Controls.Label {
                                Layout.fillWidth: true
                                visible: root.backend.stale
                                text: qsTr("Repositories out of date: refresh them")
                                color: Kirigami.Theme.neutralTextColor
                                wrapMode: Text.Wrap
                            }
                        }
                        Fact {
                            heading: qsTr("System drive")
                            value: root.backend.driveText
                            valueColor: root.backend.driveLow ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.textColor
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.largeSpacing

                    Controls.Switch {
                        text: qsTr("Accept license agreements")
                        checked: root.backend.licenses
                        onToggled: root.backend.licenses = checked
                        Controls.ToolTip.visible: hovered
                        Controls.ToolTip.delay: Kirigami.Units.toolTipDelay
                        Controls.ToolTip.text: qsTr("Adds --auto-agree-with-licenses. Leave this off if you want zypper to stop when a new license requires review.")
                    }
                    Item { Layout.fillWidth: true }
                    Controls.Button {
                        visible: root.backend.flatpakShown
                        text: root.backend.flatpakText
                        icon.name: "flatpak-discover"
                        enabled: root.backend.canUpdateFlatpak
                        onClicked: root.backend.confirmFlatpakUpdate()
                    }
                    Controls.Button {
                        text: root.backend.installText
                        icon.name: "run-install"
                        highlighted: root.backend.canInstall
                        enabled: root.backend.canInstall
                        onClicked: root.backend.confirmUpgrade()
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Kirigami.Heading {
                        level: 4
                        text: qsTr("Update details")
                    }
                    Controls.Label {
                        Layout.fillWidth: true
                        horizontalAlignment: Text.AlignRight
                        text: root.backend.command
                        color: Kirigami.Theme.disabledTextColor
                        elide: Text.ElideLeft
                    }
                }

                Card {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    Controls.ScrollView {
                        anchors.fill: parent
                        anchors.margins: 1

                        Controls.TextArea {
                            id: details
                            objectName: "details"
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.NoWrap
                            font.family: "monospace"
                            placeholderText: qsTr("Update information will appear here.")
                            background: null
                            text: root.backend.outputSoFar
                        }
                    }
                }
            }

            // ===== Repositories
            ColumnLayout {
                spacing: Kirigami.Units.largeSpacing

                Controls.Label {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    color: Kirigami.Theme.disabledTextColor
                    text: qsTr("Where your software comes from. openSUSE's own repositories come with the system; others, such as Packman for multimedia codecs or NVIDIA for graphics drivers, are run by other people. Tick repositories to remove, refresh or switch to them; the pencil changes one.")
                }

                Card {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    ListView {
                        id: repoList
                        anchors.fill: parent
                        anchors.margins: 1
                        clip: true
                        model: root.repos.rows
                        Controls.ScrollBar.vertical: Controls.ScrollBar {}

                        delegate: Controls.ItemDelegate {
                            id: repoRow
                            required property var modelData
                            required property int index
                            width: ListView.view.width
                            enabled: root.backend.idle
                            onClicked: root.repoPicks = root.pick(root.repoPicks, modelData.alias, !(root.repoPicks[modelData.alias] === true))
                            onDoubleClicked: repoEditDialog.start(modelData)

                            contentItem: RowLayout {
                                spacing: Kirigami.Units.largeSpacing
                                opacity: repoRow.modelData.enabled ? 1 : 0.6

                                Controls.CheckBox {
                                    checked: root.repoPicks[repoRow.modelData.alias] === true
                                    onToggled: root.repoPicks = root.pick(root.repoPicks, repoRow.modelData.alias, checked)
                                    Accessible.name: repoRow.modelData.name
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 0
                                    RowLayout {
                                        Layout.fillWidth: true
                                        Controls.Label {
                                            text: repoRow.modelData.name
                                            font.weight: Font.DemiBold
                                            elide: Text.ElideRight
                                            Layout.maximumWidth: repoRow.width * 0.6
                                        }
                                        Controls.Label {
                                            text: repoRow.modelData.kind
                                            color: repoRow.modelData.kind === "Third party" ? Kirigami.Theme.neutralTextColor
                                                 : repoRow.modelData.kind === "Community (OBS)" ? Kirigami.Theme.linkColor
                                                 : Kirigami.Theme.disabledTextColor
                                        }
                                        Item { Layout.fillWidth: true }
                                    }
                                    Controls.Label {
                                        Layout.fillWidth: true
                                        text: [qsTr("Priority %1").arg(repoRow.modelData.priority),
                                               repoRow.modelData.enabled ? qsTr("enabled") : qsTr("off"),
                                               repoRow.modelData.autorefresh ? qsTr("refreshed automatically") : qsTr("not refreshed automatically"),
                                               repoRow.modelData.gpgcheck ? "" : qsTr("signature checks OFF")]
                                              .filter(s => s !== "").join(" · ")
                                        color: repoRow.modelData.gpgcheck ? Kirigami.Theme.disabledTextColor : Kirigami.Theme.negativeTextColor
                                        font: Kirigami.Theme.smallFont
                                        elide: Text.ElideRight
                                    }
                                    Controls.Label {
                                        Layout.fillWidth: true
                                        text: repoRow.modelData.url
                                        color: Kirigami.Theme.disabledTextColor
                                        font: Kirigami.Theme.smallFont
                                        elide: Text.ElideMiddle
                                    }
                                }
                                Controls.ToolButton {
                                    icon.name: "document-edit"
                                    display: Controls.AbstractButton.IconOnly
                                    text: qsTr("Edit %1").arg(repoRow.modelData.name)
                                    onClicked: repoEditDialog.start(repoRow.modelData)
                                    Controls.ToolTip.visible: hovered
                                    Controls.ToolTip.text: qsTr("Name, priority, on or off, automatic refresh")
                                }
                            }
                        }

                        Kirigami.PlaceholderMessage {
                            anchors.centerIn: parent
                            width: parent.width - Kirigami.Units.gridUnit * 4
                            visible: repoList.count === 0
                            text: root.repos.loaded ? qsTr("No repositories") : qsTr("Reading the repositories…")
                        }
                    }
                }

                Controls.Label {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: root.repos.status
                    color: Kirigami.Theme.disabledTextColor
                }
            }

            // ===== Signing Keys
            ColumnLayout {
                spacing: Kirigami.Units.largeSpacing

                Controls.Label {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    color: Kirigami.Theme.disabledTextColor
                    text: qsTr("Every package is signed. zypper installs packages only when a key in this list made the signature, so each key here is someone you trust to install software on this computer.")
                }

                Card {
                    Layout.fillWidth: true
                    Layout.fillHeight: true

                    ListView {
                        id: keyList
                        anchors.fill: parent
                        anchors.margins: 1
                        clip: true
                        model: root.keys.rows
                        Controls.ScrollBar.vertical: Controls.ScrollBar {}

                        delegate: Controls.ItemDelegate {
                            id: keyRow
                            required property var modelData
                            width: ListView.view.width
                            enabled: root.backend.idle
                            onClicked: root.keyPicks = root.pick(root.keyPicks, modelData.package, !(root.keyPicks[modelData.package] === true))

                            contentItem: RowLayout {
                                spacing: Kirigami.Units.largeSpacing

                                Controls.CheckBox {
                                    checked: root.keyPicks[keyRow.modelData.package] === true
                                    onToggled: root.keyPicks = root.pick(root.keyPicks, keyRow.modelData.package, checked)
                                    Accessible.name: keyRow.modelData.owner
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 0
                                    Controls.Label {
                                        Layout.fillWidth: true
                                        text: keyRow.modelData.owner
                                        font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                    }
                                    Controls.Label {
                                        Layout.fillWidth: true
                                        text: [qsTr("Key %1").arg(keyRow.modelData.id),
                                               keyRow.modelData.created ? qsTr("created %1").arg(keyRow.modelData.created) : "",
                                               keyRow.modelData.system ? qsTr("openSUSE / SUSE") : ""]
                                              .filter(s => s !== "").join(" · ")
                                        color: Kirigami.Theme.disabledTextColor
                                        font: Kirigami.Theme.smallFont
                                        elide: Text.ElideRight
                                    }
                                }
                            }
                        }

                        Kirigami.PlaceholderMessage {
                            anchors.centerIn: parent
                            width: parent.width - Kirigami.Units.gridUnit * 4
                            visible: keyList.count === 0
                            text: root.keys.loaded ? qsTr("No signing keys") : qsTr("Reading the keys…")
                        }
                    }
                }

                Controls.Label {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: root.keys.status
                    color: Kirigami.Theme.disabledTextColor
                }
            }
        }
    }

    // ===================================================================== the question dialog
    // Every question the Python side asks (ask()): text, buttons, and maybe a text field or choices.
    Kirigami.Dialog {
        id: askDialog
        objectName: "askDialog"

        property var question: ({ buttons: [], choices: [] })
        property var waiting: []
        property bool answered: false
        property int choice: -1

        function ask(q) {
            if (visible) {
                waiting = waiting.concat([q]);
                return;
            }
            question = q;
            answered = false;
            choice = q.choice;
            field.text = q.fieldText;
            open();
        }

        function reply(key) {
            if (answered)
                return;
            answered = true;
            root.backend.answer(question.id, key, field.text, choice);
            close();
        }

        title: question.title || ""
        preferredWidth: Kirigami.Units.gridUnit * 34
        standardButtons: Kirigami.Dialog.NoButton
        onClosed: {
            if (!answered) {
                answered = true;
                root.backend.answer(question.id, "", "", -1);
            }
            if (waiting.length > 0) {
                const next = waiting[0];
                waiting = waiting.slice(1);
                Qt.callLater(() => ask(next));
            }
        }

        customFooterActions: []
        footer: Controls.DialogButtonBox {
            Repeater {
                model: askDialog.question.buttons
                delegate: Controls.Button {
                    required property var modelData
                    text: modelData.label
                    highlighted: modelData.primary
                    icon.name: modelData.destructive ? "dialog-warning" : ""
                    Controls.DialogButtonBox.buttonRole: Controls.DialogButtonBox.AcceptRole
                    onClicked: askDialog.reply(modelData.key)
                }
            }
            Controls.Button {
                text: qsTr("Cancel")
                icon.name: "dialog-cancel"
                Controls.DialogButtonBox.buttonRole: Controls.DialogButtonBox.RejectRole
                onClicked: askDialog.reply("")
            }
        }

        ColumnLayout {
            spacing: Kirigami.Units.largeSpacing

            RowLayout {
                spacing: Kirigami.Units.largeSpacing
                Kirigami.Icon {
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredWidth: Kirigami.Units.iconSizes.large
                    Layout.preferredHeight: Kirigami.Units.iconSizes.large
                    source: askDialog.question.kind === "warning" ? "dialog-warning"
                          : askDialog.question.kind === "error" ? "dialog-error"
                          : askDialog.question.kind === "information" ? "dialog-information" : "dialog-question"
                }
                Controls.ScrollView {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(askText.implicitHeight, Kirigami.Units.gridUnit * 18)
                    Controls.Label {
                        id: askText
                        width: askDialog.preferredWidth - Kirigami.Units.iconSizes.large - Kirigami.Units.gridUnit * 3
                        text: askDialog.question.text || ""
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                        font.family: askDialog.question.mono ? "monospace" : Kirigami.Theme.defaultFont.family
                    }
                }
            }

            Controls.ButtonGroup { id: choiceGroup }
            Repeater {
                model: askDialog.question.choices
                delegate: ColumnLayout {
                    required property var modelData
                    required property int index
                    spacing: 0
                    Layout.fillWidth: true
                    Controls.RadioButton {
                        text: modelData.title
                        checked: askDialog.choice === index
                        Controls.ButtonGroup.group: choiceGroup
                        onToggled: if (checked) askDialog.choice = index
                    }
                    Controls.Label {
                        Layout.fillWidth: true
                        Layout.leftMargin: Kirigami.Units.gridUnit * 2
                        visible: text !== ""
                        text: modelData.text
                        wrapMode: Text.Wrap
                        color: Kirigami.Theme.disabledTextColor
                    }
                }
            }

            Controls.Label {
                visible: askDialog.question.field === true
                text: askDialog.question.fieldLabel || ""
            }
            Controls.TextField {
                id: field
                Layout.fillWidth: true
                visible: askDialog.question.field === true
                onAccepted: askDialog.reply(askDialog.question.buttons[0].key)
            }
        }
    }

    // ===================================================================== repositories
    Kirigami.Dialog {
        id: repoAddDialog
        objectName: "repoAddDialog"

        readonly property var presets: root.repos.presets
        readonly property bool custom: presetBox.currentIndex >= presets.length
        property bool aliasTouched: false

        function start() {
            presetBox.currentIndex = 0;
            fill();
            open();
        }

        function fill() {
            aliasTouched = false;
            const p = custom ? null : presets[presetBox.currentIndex];
            nameField.text = p ? p.name : "";
            aliasField.text = p ? p.alias : "";
            urlField.text = p ? p.url : "";
            keyField.text = p ? (p.key_url || "") : "";
            prioritySpin.value = p ? p.priority : 99;
            refreshSwitch.checked = true;
        }

        title: qsTr("Add a Repository")
        preferredWidth: Kirigami.Units.gridUnit * 36
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [
            Kirigami.Action {
                text: qsTr("Next…")
                icon.name: "go-next"
                onTriggered: {
                    const ok = root.repos.add({
                        preset: repoAddDialog.custom ? -1 : presetBox.currentIndex,
                        name: nameField.text, alias: aliasField.text, url: urlField.text, keyUrl: keyField.text,
                        priority: prioritySpin.value, autorefresh: refreshSwitch.checked
                    });
                    if (ok)
                        repoAddDialog.close();
                }
            }
        ]

        Kirigami.FormLayout {
            Controls.ComboBox {
                id: presetBox
                Kirigami.FormData.label: qsTr("Repository:")
                Layout.fillWidth: true
                model: repoAddDialog.presets.map(p => p.title).concat([qsTr("Another repository (enter its address)")])
                onActivated: repoAddDialog.fill()
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.maximumWidth: Kirigami.Units.gridUnit * 24
                wrapMode: Text.Wrap
                color: Kirigami.Theme.disabledTextColor
                text: repoAddDialog.custom
                      ? qsTr("Enter the repository's address, as its website gives it for openSUSE. Addresses may use $releasever for the openSUSE version.")
                      : (repoAddDialog.presets[presetBox.currentIndex] || {}).about || ""
            }
            Controls.TextField {
                id: nameField
                Kirigami.FormData.label: qsTr("Name:")
                onTextEdited: if (repoAddDialog.custom && !repoAddDialog.aliasTouched) aliasField.text = root.repos.aliasFor(text)
            }
            Controls.TextField {
                id: aliasField
                Kirigami.FormData.label: qsTr("Alias (short name):")
                readOnly: !repoAddDialog.custom
                onTextEdited: repoAddDialog.aliasTouched = true
            }
            Controls.TextField {
                id: urlField
                Kirigami.FormData.label: qsTr("Address:")
                Layout.fillWidth: true
                readOnly: !repoAddDialog.custom
                placeholderText: "https://…"
            }
            Controls.TextField {
                id: keyField
                Kirigami.FormData.label: qsTr("Signing key address:")
                Layout.fillWidth: true
                readOnly: !repoAddDialog.custom
                placeholderText: qsTr("Empty: the repository's own key")
            }
            Controls.SpinBox {
                id: prioritySpin
                Kirigami.FormData.label: qsTr("Priority:")
                from: 1
                to: 200
            }
            Controls.Switch {
                id: refreshSwitch
                text: qsTr("Refresh it automatically")
            }
            Kirigami.InlineMessage {
                Layout.fillWidth: true
                type: Kirigami.MessageType.Warning
                text: repoAddDialog.opened ? root.repos.alreadyAdded(repoAddDialog.custom ? -1 : presetBox.currentIndex, urlField.text) : ""
                visible: text !== ""
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.maximumWidth: Kirigami.Units.gridUnit * 24
                wrapMode: Text.Wrap
                color: Kirigami.Theme.disabledTextColor
                text: qsTr("Packages from a repository are installed with administrator rights, so add only repositories from people you trust. Before anything is added you see its signing key and decide whether to trust it.")
            }
        }
    }

    Kirigami.Dialog {
        id: repoEditDialog
        objectName: "repoEditDialog"

        property var repo: ({})

        function start(r) {
            repo = r;
            editName.text = r.name;
            editPriority.value = r.priority;
            editEnabled.checked = r.enabled;
            editRefresh.checked = r.autorefresh;
            open();
        }

        title: qsTr("Edit %1").arg(repo.name || "")
        preferredWidth: Kirigami.Units.gridUnit * 32
        standardButtons: Kirigami.Dialog.Cancel
        customFooterActions: [
            Kirigami.Action {
                text: qsTr("Save")
                icon.name: "document-save"
                enabled: root.backend.idle
                onTriggered: {
                    repoEditDialog.close();
                    root.repos.save(repoEditDialog.repo.alias, editName.text, editPriority.value,
                                    editEnabled.checked, editRefresh.checked);
                }
            }
        ]

        Kirigami.FormLayout {
            Controls.TextField {
                id: editName
                Kirigami.FormData.label: qsTr("Name:")
            }
            Controls.Label {
                Kirigami.FormData.label: qsTr("Address:")
                Layout.fillWidth: true
                Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                text: repoEditDialog.repo.url || ""
                wrapMode: Text.WrapAnywhere
            }
            Controls.Label {
                Kirigami.FormData.label: qsTr("Alias:")
                text: repoEditDialog.repo.alias || ""
            }
            Controls.SpinBox {
                id: editPriority
                Kirigami.FormData.label: qsTr("Priority:")
                from: 1
                to: 200
            }
            Controls.Switch {
                id: editEnabled
                text: qsTr("Use this repository (enabled)")
            }
            Controls.Switch {
                id: editRefresh
                text: qsTr("Refresh it automatically")
            }
            Controls.Label {
                Layout.fillWidth: true
                Layout.maximumWidth: Kirigami.Units.gridUnit * 22
                wrapMode: Text.Wrap
                color: Kirigami.Theme.disabledTextColor
                text: qsTr("A lower priority number wins: when two repositories offer the same package, it comes from the one with the lower number. 99 is normal; Packman is usually 90 so its codec versions win.")
            }
        }
    }

    Kirigami.PromptDialog {
        id: keyUrlDialog
        objectName: "keyUrlDialog"

        title: qsTr("Import a Signing Key")
        subtitle: qsTr("The key's web address:")
        standardButtons: Kirigami.Dialog.Cancel
        onOpened: keyUrl.text = ""
        customFooterActions: [
            Kirigami.Action {
                text: qsTr("Download")
                icon.name: "download"
                enabled: keyUrl.text.trim() !== ""
                onTriggered: {
                    keyUrlDialog.close();
                    root.keys.importUrl(keyUrl.text);
                }
            }
        ]

        Controls.TextField {
            id: keyUrl
            placeholderText: "https://…"
        }
    }

    // ===================================================================== pages over the window
    Component {
        id: preferencesPage

        FormCard.FormCardPage {
            id: prefs
            title: qsTr("Preferences")

            property var p: root.backend.preferences()

            actions: [
                Kirigami.Action {
                    text: qsTr("Save")
                    icon.name: "document-save"
                    onTriggered: root.backend.savePreferences({
                        discoverOff: discoverSwitch.checked, flathubFirst: flathubSwitch.checked,
                        flatpak: flatpakSwitch.checked, tray: traySwitch.checked, autostart: autostartSwitch.checked,
                        notify: notifySwitch.checked, interval: intervalSpin.value,
                        tvNotice: tvNoticeSwitch.checked
                    })
                },
                Kirigami.Action {
                    text: qsTr("Cancel")
                    icon.name: "dialog-cancel"
                    onTriggered: root.pageStack.layers.pop()
                }
            ]

            FormCard.FormHeader { title: qsTr("Discover") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormSwitchDelegate {
                    id: discoverSwitch
                    text: qsTr("Turn off system updates in Discover (update with this app only)")
                    checked: prefs.p.discoverOff
                    enabled: prefs.p.packagekitPresent
                    description: prefs.p.packagekitPresent
                        ? qsTr("Discover installs system updates through PackageKit, which often conflicts with zypper (\"System management is locked\", half-finished updates). This stops PackageKit and keeps it from starting, and hides Discover's update notifications. Discover can still install Flatpak apps (from Flathub) and firmware updates, but not apps from the openSUSE repositories: install those with zypper, or turn on Flathub first below. Other tools that use PackageKit stop working too; Cockpit hides its Software Updates page while PackageKit is off. Changing it asks for your administrator password.")
                        : qsTr("PackageKit isn't installed, so Discover can't install system updates anyway.")
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSwitchDelegate {
                    id: flathubSwitch
                    text: qsTr("Open apps from Flathub first in Discover")
                    checked: prefs.p.flathubFirst
                    enabled: prefs.p.flathubFirstAvailable
                    description: prefs.p.flathubFirstAvailable
                        ? qsTr("When an app is available from both Flathub and openSUSE, Discover shows and installs the Flathub version, which works even with PackageKit turned off. This is Discover's own \"Make default\" setting; it needs no password.")
                        : qsTr("Needs Discover with Flatpak support (discover6-backend-flatpak) and Flatpak.")
                }
            }

            FormCard.FormHeader { title: qsTr("Flatpak") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormSwitchDelegate {
                    id: flatpakSwitch
                    text: qsTr("Also check for and install Flatpak app updates")
                    checked: prefs.p.flatpak
                    enabled: prefs.p.flatpakInstalled
                    description: prefs.p.flatpakInstalled
                        ? qsTr("Flatpak apps and runtimes are updated with flatpak update, separately from the system updates. Apps installed for all users may ask for your administrator password.")
                        : qsTr("Flatpak isn't installed.")
                }
            }

            FormCard.FormHeader { title: qsTr("Disk Space and Snapshots") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormButtonDelegate {
                    icon.name: "drive-harddisk"
                    text: qsTr("Disk Space & Snapshots…")
                    description: qsTr("System drive: %1. Free-space check before updates, snapshot limits and cleanup.").arg(prefs.p.driveText)
                    onClicked: root.openSpace()
                }
            }

            FormCard.FormHeader { title: qsTr("System Tray") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormSwitchDelegate {
                    id: traySwitch
                    text: qsTr("Keep running in the system tray and check for updates there")
                    checked: prefs.p.tray
                    enabled: prefs.p.trayAvailable
                    description: prefs.p.trayText
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSwitchDelegate {
                    id: autostartSwitch
                    text: qsTr("Start in the system tray when I log in")
                    checked: prefs.p.autostart
                    enabled: prefs.p.trayAvailable && traySwitch.checked
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSwitchDelegate {
                    id: notifySwitch
                    text: qsTr("Show a notification when updates are available")
                    checked: prefs.p.notify
                    enabled: prefs.p.trayAvailable && traySwitch.checked
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSpinBoxDelegate {
                    id: intervalSpin
                    label: qsTr("Check for updates every … hours")
                    from: 1
                    to: 24
                    value: prefs.p.interval
                    enabled: prefs.p.trayAvailable && traySwitch.checked
                }
            }

            FormCard.FormHeader { title: qsTr("Password") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormSwitchDelegate {
                    id: passwordFreeSwitch
                    text: qsTr("Install updates without asking for my password")
                    checked: root.backend.passwordFree
                    enabled: prefs.p.passwordFreeAvailable
                    description: prefs.p.passwordFreeAvailable
                        ? qsTr("Only installing system and app updates, and only at this computer. Repositories, keys and snapshots still ask. Changing this asks for the password once and applies at once.")
                        : qsTr("Needs the installed package (chameleon-updater).")
                    onToggled: {
                        root.backend.setPasswordFree(checked);
                        checked = Qt.binding(() => root.backend.passwordFree);   // the real state, once it's done
                    }
                }
            }

            FormCard.FormHeader { title: qsTr("TV (Plasma Bigscreen)") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormSwitchDelegate {
                    id: tvNoticeSwitch
                    text: qsTr("Show \u201cUpdates available\u201d on the TV")
                    checked: prefs.p.tvNotice
                    description: qsTr("In Plasma Bigscreen, a small notice in the top right corner of the screen, at most once a day for the same updates. It waits while a video plays. Turning it on takes effect at the next login.")
                }
            }
        }
    }

    Component {
        id: spacePage

        FormCard.FormCardPage {
            id: spaceView
            title: qsTr("Disk Space & Snapshots")

            readonly property var s: root.space
            property var limits: s.limits
            property var snapPicks: ({})
            readonly property var pickedSnapshots: s.snapshots.filter(r => snapPicks[r.number] === true && !r.locked).map(r => r.number)

            function setLimits(values) {
                numberSpin.value = values.number;
                importantSpin.value = values.important;
                shareSpin.value = values.space;
                freeSpin.value = values.free;
                timelineSwitch.checked = values.timeline;
            }

            Component.onCompleted: setLimits(limits)

            actions: [
                Kirigami.Action {
                    text: qsTr("Free Up Space…")
                    icon.name: "edit-clear-all"
                    enabled: root.backend.idle && spaceView.s.helperPresent
                    onTriggered: freeDialog.open()
                },
                Kirigami.Action {
                    text: qsTr("Close")
                    icon.name: "dialog-close"
                    onTriggered: root.pageStack.layers.pop()
                }
            ]

            FormCard.FormHeader { title: qsTr("System Drive") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.AbstractFormDelegate {
                    background: null
                    contentItem: ColumnLayout {
                        Controls.Label {
                            text: spaceView.s.driveText + (spaceView.s.driveLow ? " — " + qsTr("low") : "")
                            color: spaceView.s.driveLow ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.textColor
                            font.weight: Font.DemiBold
                        }
                        Controls.ProgressBar {
                            Layout.fillWidth: true
                            from: 0
                            to: 1
                            value: spaceView.s.driveUsed
                        }
                        Controls.Label {
                            Layout.fillWidth: true
                            visible: spaceView.s.homeOnDrive
                            wrapMode: Text.Wrap
                            color: Kirigami.Theme.disabledTextColor
                            text: qsTr("Your home folder is on this drive too, so large downloads, videos or virtual machines there also use this space.")
                        }
                    }
                }
            }

            FormCard.FormHeader { title: qsTr("Before Installing Updates") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                FormCard.FormSwitchDelegate {
                    id: checkSwitch
                    text: qsTr("Check that there's enough free space for the update first")
                    checked: spaceView.s.checkBefore
                    onToggled: spaceView.s.saveChoices(checked, autoBox.currentIndex === 1)
                    description: qsTr("On a drive with snapshots an update needs about three times its download size: the download, the new files, and the old files that the \"before\" snapshot keeps.")
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormComboBoxDelegate {
                    id: autoBox
                    text: qsTr("If there isn't enough")
                    enabled: checkSwitch.checked
                    model: [qsTr("Ask me what to do"), qsTr("Remove old update snapshots and downloaded packages automatically")]
                    currentIndex: spaceView.s.autoFree ? 1 : 0
                    displayMode: FormCard.FormComboBoxDelegate.ComboBox
                    description: qsTr("Removing snapshots always keeps the newest pair, the running system and the default snapshot.")
                    onActivated: spaceView.s.saveChoices(checkSwitch.checked, currentIndex === 1)
                }
            }

            FormCard.FormHeader { title: qsTr("Snapshot Limits") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0
                enabled: spaceView.s.hasSnapper

                FormCard.FormComboBoxDelegate {
                    text: qsTr("Preset")
                    model: [qsTr("Custom")].concat(spaceView.s.presets.map(p => p.name))
                    currentIndex: 0
                    displayMode: FormCard.FormComboBoxDelegate.ComboBox
                    onActivated: if (currentIndex > 0) spaceView.setLimits(spaceView.s.presets[currentIndex - 1])
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSpinBoxDelegate {
                    id: numberSpin
                    label: qsTr("Keep at most this many snapshots from updates")
                    from: 2
                    to: 50
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSpinBoxDelegate {
                    id: importantSpin
                    label: qsTr("Keep at most this many important snapshots (kernel and big updates)")
                    from: 2
                    to: 50
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSpinBoxDelegate {
                    id: shareSpin
                    label: qsTr("Snapshots may use at most this share of the drive (%)")
                    from: 5
                    to: 90
                    enabled: spaceView.s.quota
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSpinBoxDelegate {
                    id: freeSpin
                    label: qsTr("Keep at least this share of the drive free (%)")
                    from: 0
                    to: 50
                    enabled: spaceView.s.quota
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormSwitchDelegate {
                    id: timelineSwitch
                    text: qsTr("Also take a snapshot every hour (timeline snapshots)")
                }
                FormCard.FormDelegateSeparator {}
                FormCard.FormButtonDelegate {
                    icon.name: "document-save"
                    text: qsTr("Save Snapshot Limits…")
                    enabled: root.backend.idle && spaceView.s.helperPresent
                    onClicked: spaceView.s.saveLimits({
                        number: numberSpin.value, important: importantSpin.value, space: shareSpin.value,
                        free: freeSpin.value, timeline: timelineSwitch.checked
                    })
                }
            }
            FormCard.FormSectionText {
                text: !spaceView.s.hasSnapper
                      ? qsTr("Snapper isn't set up for the system drive (it isn't btrfs, or snapper isn't installed), so there are no snapshots to manage.")
                      : !spaceView.s.quota
                        ? qsTr("The two share limits need btrfs quotas, which are off on this system; only the snapshot counts apply.")
                        : qsTr("Snapper removes the oldest snapshots past these limits. With the share limits it may keep fewer than the counts above when the drive gets full, but never fewer than 2.")
            }

            FormCard.FormHeader { title: qsTr("Snapshots") }
            FormCard.FormCard {
                _cornerRadius: cardWidthRestricted ? root.cardRadius : 0

                FormCard.FormButtonDelegate {
                    icon.name: spaceView.s.listed ? "view-refresh" : "view-list-details"
                    text: spaceView.s.listed ? qsTr("Reload") : qsTr("Show Snapshots")
                    description: spaceView.s.helperPresent ? spaceView.s.listText
                                                           : qsTr("The administrator helper (chameleon-updater-helper) isn't installed.")
                    enabled: spaceView.s.hasSnapper && spaceView.s.helperPresent && !spaceView.s.loading
                    onClicked: spaceView.s.loadSnapshots()
                }

                Repeater {
                    model: spaceView.s.snapshots
                    delegate: ColumnLayout {
                        id: snapItem
                        required property var modelData
                        Layout.fillWidth: true
                        spacing: 0
                        FormCard.FormDelegateSeparator {}
                        FormCard.FormCheckDelegate {
                            Layout.fillWidth: true
                            text: "#" + snapItem.modelData.number + "  " + snapItem.modelData.date + "  " + snapItem.modelData.kind
                            description: [snapItem.modelData.description,
                                          snapItem.modelData.used ? qsTr("only in it: %1").arg(snapItem.modelData.used) : "",
                                          snapItem.modelData.notes].filter(s => s !== "").join(" · ")
                            enabled: !snapItem.modelData.locked
                            checked: spaceView.snapPicks[snapItem.modelData.number] === true
                            onToggled: spaceView.snapPicks = root.pick(spaceView.snapPicks, snapItem.modelData.number, checked)
                        }
                    }
                }

                FormCard.FormDelegateSeparator { visible: spaceView.s.listed }
                FormCard.FormButtonDelegate {
                    visible: spaceView.s.listed
                    icon.name: "edit-delete"
                    text: qsTr("Delete Selected…")
                    enabled: root.backend.idle && spaceView.pickedSnapshots.length > 0
                    onClicked: spaceView.s.deleteSnapshots(spaceView.pickedSnapshots)
                }
            }

            Kirigami.PromptDialog {
                id: freeDialog
                title: qsTr("Free up space")
                subtitle: qsTr("Choose what to clean up. Your own files aren't touched. To remove particular snapshots, tick them in the list and press Delete Selected.")
                standardButtons: Kirigami.Dialog.Cancel
                customFooterActions: [
                    Kirigami.Action {
                        text: qsTr("Free Up Space")
                        icon.name: "edit-clear-all"
                        onTriggered: {
                            freeDialog.close();
                            spaceView.s.freeUp({ limits: freeLimits.checked, cache: freeCache.checked,
                                                 journal: freeJournal.checked, flatpak: freeFlatpak.checked,
                                                 balance: freeBalance.checked });
                        }
                    }
                ]
                ColumnLayout {
                    Controls.CheckBox {
                        id: freeLimits
                        text: qsTr("Remove snapshots beyond the snapshot limits")
                        checked: spaceView.s.hasSnapper
                        enabled: spaceView.s.hasSnapper
                    }
                    Controls.CheckBox {
                        id: freeCache
                        text: qsTr("Remove downloaded package files (zypper clean)")
                        checked: true
                    }
                    Controls.CheckBox {
                        id: freeJournal
                        text: qsTr("Shrink the system log to 200 MB (journalctl --vacuum-size)")
                        checked: true
                    }
                    Controls.CheckBox {
                        id: freeFlatpak
                        text: qsTr("Remove Flatpak runtimes no app uses any more")
                        checked: root.backend.flatpakShown
                    }
                    Controls.CheckBox {
                        id: freeBalance
                        text: qsTr("Compact the drive afterwards (btrfs balance; can take several minutes)")
                    }
                }
            }
        }
    }

    Component {
        id: changelogPage

        Kirigami.ScrollablePage {
            title: qsTr("Change Log")
            actions: Kirigami.Action {
                text: qsTr("Close")
                icon.name: "dialog-close"
                onTriggered: root.pageStack.layers.pop()
            }
            Controls.TextArea {
                readOnly: true
                wrapMode: TextEdit.Wrap
                font.family: "monospace"
                text: root.backend.changelog()
            }
        }
    }
}

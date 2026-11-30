import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui
import "Model.js" as Model

Panel {
  id: root
  moduleName: "ricardofelixb.fork-maintenance"
  ipcTarget: "ricardofelixb.fork-maintenance"
  manageIpc: false

  readonly property color foreground: bar ? bar.foreground : Color.foreground
  readonly property color urgent: bar ? bar.urgent : Color.urgent
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string forkGlyph: "󰘬"

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  // The plugin loader assigns bar before it shows the widget; the first listing waits for it.
  onBarChanged: if (bar) Qt.callLater(function() { forks.initialize() })
  function browse(url) {
    var safe = Model.safeUrl(url)
    if (safe !== "") Qt.openUrlExternally(safe)
  }

  onOpenedChanged: {
    forks.runStarted = false
    if (!opened) return
    forks.skillsDue = true
    forks.forgetListings()  // the Agent section lists the roles' models again
    forks.refresh(true)
    forks.loadMachines()
    if (panelFlick) panelFlick.contentY = 0
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  Service { id: forks }

  property bool resetConfirmOpen: false
  property bool resetReview: false  // the reset asked for is of the reviewer's instructions
  property string copiesSlug: ""  // the fork whose copies are listed one by one
  property bool foldersEditing: false
  property bool addingMachine: false  // "Add a machine" open: the tailnet's peers and an ssh host field
  property string findingsText: ""  // the review findings on show in their popup; empty while it is closed

  // A role's model and effort, under its harness: lists of what the harness offers, a typed model where it lists none,
  // no effort where it has no effort control or the model carries its level; a custom command's {model} and {effort}.
  component Tuning: ColumnLayout {
    id: tuning
    // Inline components don't see the panel's ids: it and its service are handed in.
    property var service: null
    property var owner: null
    property bool forReview: false
    readonly property var role: tuning.service ? Model.tuningOf(tuning.service.agent, tuning.service.review, forReview) : null
    readonly property var held: role && role.preset !== "" ? tuning.service.listings[role.preset] : undefined
    readonly property var listing: typeof held === "object" && held !== null ? held : null
    readonly property string model: role ? role.model : ""
    readonly property string effort: role ? role.effort : ""
    readonly property var levels: Model.effortLevels(listing, model)
    visible: role !== null
    spacing: Style.space(4)

    function pick(flag, value, current) {
      if (value !== (current || Model.DEFAULT)) tuning.service.setTuning(forReview, flag, value)
    }

    Text {
      textFormat: Text.PlainText
      visible: tuning.held === "listing"
      text: "listing models…"
      color: tuning.owner.dim
      font.family: tuning.owner.fontFamily
      font.pixelSize: Style.font.caption
    }

    RowLayout {
      visible: tuning.listing !== null
      Layout.fillWidth: true
      spacing: Style.space(8)

      SearchableDropdown {
        id: modelList
        visible: tuning.listing !== null && tuning.listing.listed
        Layout.fillWidth: true
        label: "Model"
        fontFamily: tuning.owner.fontFamily
        value: tuning.model || Model.DEFAULT
        options: Model.modelOptions(tuning.listing, tuning.model)
        onChanged: function(value) {
          tuning.pick("--model", value, tuning.model)
          modelList.value = Qt.binding(function() { return tuning.model || Model.DEFAULT })
        }
      }

      ColumnLayout {
        visible: tuning.listing !== null && !tuning.listing.listed
        Layout.fillWidth: true
        spacing: Style.space(2)

        TextField {
          Layout.fillWidth: true
          text: tuning.model
          placeholderText: "Model name, passed to " + (tuning.role ? tuning.role.name : "") + " as is"
          color: tuning.owner.foreground
          font.family: tuning.owner.fontFamily
          font.pixelSize: Style.font.caption
          onEditingFinished: if (text.trim() !== tuning.model) tuning.pick("--model", text.trim() || Model.DEFAULT, tuning.model)
        }

        Flow {
          Layout.fillWidth: true
          spacing: Style.space(4)

          Repeater {
            model: tuning.listing !== null ? tuning.listing.suggestions : []

            Button {
              required property string modelData
              text: modelData
              bordered: tuning.model === modelData
              foreground: tuning.owner.foreground
              fontFamily: tuning.owner.fontFamily
              fontSize: Style.font.caption
              tooltipText: "Use " + modelData
              onClicked: tuning.pick("--model", modelData, tuning.model)
            }
          }
        }
      }

      Dropdown {
        id: effortList
        visible: tuning.levels.length > 0
        label: "Effort"
        fontFamily: tuning.owner.fontFamily
        value: tuning.effort || Model.DEFAULT
        options: Model.effortOptions(tuning.listing, tuning.model)
        onChanged: function(value) {
          tuning.pick("--effort", value, tuning.effort)
          effortList.value = Qt.binding(function() { return tuning.effort || Model.DEFAULT })
        }
      }
    }

    RowLayout {
      visible: tuning.role !== null && tuning.role.custom
      Layout.fillWidth: true
      spacing: Style.space(8)

      TextField {
        Layout.fillWidth: true
        text: tuning.model
        placeholderText: "{model}"
        color: tuning.owner.foreground
        font.family: tuning.owner.fontFamily
        font.pixelSize: Style.font.caption
        onEditingFinished: if (text.trim() !== tuning.model) tuning.pick("--model", text.trim() || Model.DEFAULT, tuning.model)
      }

      TextField {
        Layout.fillWidth: true
        text: tuning.effort
        placeholderText: "{effort}"
        color: tuning.owner.foreground
        font.family: tuning.owner.fontFamily
        font.pixelSize: Style.font.caption
        onEditingFinished: if (text.trim() !== tuning.effort) tuning.pick("--effort", text.trim() || Model.DEFAULT, tuning.effort)
      }
    }
  }

  IpcHandler {
    target: root.ipcTarget
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    function refresh(): string { forks.refresh(true); return "ok" }
    function status(): string { return Model.summary(forks.status, forks.forks) }
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelVisible: false
    hasVisualContent: true
    active: forks.badgeCount > 0
    dimmed: forks.enabledCount === 0
    fixedWidth: vertical ? -1 : Math.ceil(buttonContent.implicitWidth + scaledHorizontalMargin * 2)
    tooltipText: "Fork maintenance: " + Model.summary(forks.status, forks.forks)
      + (forks.badgeCount > 0 ? " · " + forks.badgeCount + " need you" : "")
    onPressed: function(buttonCode) {
      if (buttonCode === Qt.RightButton || buttonCode === Qt.MiddleButton) forks.refresh(true)
      else root.toggle()
    }

    Row {
      id: buttonContent
      anchors.centerIn: parent
      spacing: Style.space(4)

      Text {
        textFormat: Text.PlainText
        anchors.verticalCenter: parent.verticalCenter
        text: root.forkGlyph
        color: button.active ? button.activeColor : button.foreground
        font.family: button.fontFamily
        font.pixelSize: Style.bar.iconFont
      }

      Text {
        textFormat: Text.PlainText
        visible: forks.enabledCount > 0
        anchors.verticalCenter: parent.verticalCenter
        text: String(forks.badgeCount > 0 ? forks.badgeCount : forks.enabledCount)
        color: button.active ? button.activeColor : button.foreground
        font.family: button.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
      }
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(content.implicitHeight, Style.space(560))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: if (root.resetConfirmOpen) root.resetConfirmOpen = false; else if (root.findingsText !== "") root.findingsText = ""; else root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(text) { if (text === "r" || text === "R") forks.refresh(true) }

      Flickable {
        id: panelFlick
        anchors.fill: parent
        contentWidth: width
        contentHeight: content.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
          id: content
          width: panelFlick.width
          spacing: Style.space(10)

          PanelHero {
            width: parent.width
            title: "Fork maintenance"
            meta: Model.summary(forks.status, forks.forks)
            foreground: root.foreground
            fontFamily: root.fontFamily
            iconComponent: Component {
              Text {
                textFormat: Text.PlainText
                text: root.forkGlyph
                color: forks.badgeCount > 0 ? root.urgent : root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.display
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
              }
            }
          }

          // Which machine every view below reads.
          Text {
            textFormat: Text.PlainText
            width: parent.width
            text: Model.runnerText(forks.runnerName, forks.unreachable, forks.unreachableSince)
            color: forks.unreachable ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }

          // The engine's words are shown as they come, never as rich text.
          Text {
            textFormat: Text.PlainText
            visible: forks.error !== ""
            width: parent.width
            text: forks.error
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
          }

          Text {
            textFormat: Text.PlainText
            visible: forks.status !== "ok" && forks.message !== ""
            width: parent.width
            text: forks.message
            color: forks.status === "error" ? root.urgent : root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            wrapMode: Text.WordWrap
          }

          Button {
            visible: forks.status === "logged-out"
            text: "Sign in to GitHub"
            bordered: true
            foreground: root.foreground
            fontFamily: root.fontFamily
            tooltipText: "Opens gh auth login in a terminal"
            onClicked: forks.signIn()
          }

          Repeater {
            model: forks.status === "ok" ? Model.needsRows(forks.forks) : []

            RowLayout {
              id: needRow
              required property var modelData
              width: content.width
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: needRow.modelData.text
                color: root.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                wrapMode: Text.WordWrap
              }

              Button {
                text: "Open"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                enabled: needRow.modelData.url !== ""
                tooltipText: "Opens it on GitHub"
                onClicked: root.browse(needRow.modelData.url)
              }
            }
          }

          Repeater {
            model: forks.status === "ok" ? Model.ordered(forks.forks) : []

            RowLayout {
              id: forkRow
              required property var modelData
              width: content.width
              spacing: Style.space(8)
              opacity: (Model.switchable(modelData) ? 1 : 0.5) * (forks.unreachable ? 0.5 : 1)

              ColumnLayout {
                Layout.fillWidth: true
                spacing: Style.space(1)

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: forkRow.modelData.slug
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  elide: Text.ElideRight
                }

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: Model.detail(forkRow.modelData)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                }

                Text {
                  textFormat: Text.PlainText
                  visible: forkRow.modelData.enabled && forkRow.modelData.needsYou !== undefined
                  Layout.fillWidth: true
                  text: forkRow.modelData.enabled ? Model.behindText(forkRow.modelData) + " · " + Model.lastRunText(forkRow.modelData.lastRun, Date.now()) : ""
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  elide: Text.ElideRight
                }

                RowLayout {
                  visible: Model.agentText(forkRow.modelData) !== ""
                  Layout.fillWidth: true
                  spacing: Style.space(8)

                  Text {
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    text: Model.agentText(forkRow.modelData)
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideRight
                  }

                  Button {
                    visible: Model.agentLog(forkRow.modelData) !== ""
                    text: "Open log"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    tooltipText: "Opens what the agent wrote, in your editor"
                    onClicked: forks.openLog(Model.agentLog(forkRow.modelData))
                  }

                  Button {
                    visible: Model.reviewFindings(forkRow.modelData) !== ""
                    text: "Show findings"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    tooltipText: "What the reviewer found in the agent's merge"
                    onClicked: root.findingsText = Model.reviewFindings(forkRow.modelData)
                  }
                }

                Button {
                  visible: Model.copiesText(forkRow.modelData, forks.localCopies) !== ""
                  text: Model.copiesText(forkRow.modelData, forks.localCopies)
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  tooltipText: forks.remote ? "This fork's copies on this machine, at its last update"
                    : "This fork's copies on the machine that runs the maintenance, at its last update"
                  onClicked: root.copiesSlug = root.copiesSlug === forkRow.modelData.slug ? "" : forkRow.modelData.slug
                }

                Repeater {
                  model: root.copiesSlug === forkRow.modelData.slug ? Model.copyRows(forkRow.modelData, Quickshell.env("HOME"), forks.localCopies) : []

                  Text {
                    required property var modelData
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    text: modelData.text
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }
                }

                Button {
                  visible: forkRow.modelData.enabled && forkRow.modelData.needsYou !== undefined
                  text: forkRow.modelData.enabled ? Model.prText(forkRow.modelData.pr) : ""
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  enabled: !!forkRow.modelData.pr && Model.safeUrl(forkRow.modelData.pr.url) !== ""
                  tooltipText: "Opens the sync PR on GitHub"
                  onClicked: root.browse(forkRow.modelData.pr.url)
                }

                Button {
                  visible: forkRow.modelData.enabled
                  text: forks.settingsSlug === forkRow.modelData.slug ? "Hide settings" : "Settings"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  tooltipText: "What the maintenance does with this fork"
                  onClicked: {
                    forks.settingsSlug = forks.settingsSlug === forkRow.modelData.slug ? "" : forkRow.modelData.slug
                    forks.settingNote = ""
                  }
                }

                Column {
                  id: settingsCard
                  visible: forkRow.modelData.enabled && forks.settingsSlug === forkRow.modelData.slug
                  Layout.fillWidth: true
                  spacing: Style.space(6)

                  Repeater {
                    model: settingsCard.visible ? Model.settingRows(forkRow.modelData) : []

                    RowLayout {
                      id: settingRow
                      required property var modelData
                      width: settingsCard.width
                      spacing: Style.space(8)

                      ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Style.space(1)

                        Text {
                          textFormat: Text.PlainText
                          Layout.fillWidth: true
                          text: settingRow.modelData.title
                          color: root.foreground
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.bodySmall
                          elide: Text.ElideRight
                        }

                        Text {
                          textFormat: Text.PlainText
                          Layout.fillWidth: true
                          text: settingRow.modelData.hint
                          color: root.dim
                          font.family: root.fontFamily
                          font.pixelSize: Style.font.caption
                          wrapMode: Text.WordWrap
                        }
                      }

                      ToggleSwitch {
                        checked: settingRow.modelData.on
                        foreground: root.foreground
                        Layout.alignment: Qt.AlignVCenter
                        onToggled: forks.setSetting(forkRow.modelData.slug, settingRow.modelData.name, !settingRow.modelData.on)
                      }
                    }
                  }

                  ColumnLayout {
                    width: settingsCard.width
                    spacing: Style.space(2)

                    Text {
                      textFormat: Text.PlainText
                      text: "After an update, run"
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.bodySmall
                    }

                    TextField {
                      Layout.fillWidth: true
                      text: String(forkRow.modelData.updateCommand || "")
                      placeholderText: "make install"
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      onEditingFinished: if (text.trim() !== String(forkRow.modelData.updateCommand || "")) forks.setUpdateCommand(forkRow.modelData.slug, text)
                    }

                    Text {
                      textFormat: Text.PlainText
                      Layout.fillWidth: true
                      text: "Runs in each copy of this fork that updated, in its folder: a rebuild or a reinstall. Empty runs nothing."
                      color: root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      wrapMode: Text.WordWrap
                    }
                  }

                  Text {
                    textFormat: Text.PlainText
                    visible: forks.settingNote !== ""
                    width: settingsCard.width
                    text: forks.settingNote
                    color: forks.settingFailed ? root.urgent : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }
                }
              }

              Button {
                visible: forkRow.modelData.enabled
                text: forks.syncingSlug === forkRow.modelData.slug ? "Syncing…" : "Sync now"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                enabled: forks.syncingSlug === ""
                tooltipText: "Merge upstream's news into the sync PR now, without waiting for the week"
                Layout.alignment: Qt.AlignVCenter
                onClicked: forks.syncNow(forkRow.modelData.slug)
              }

              ToggleSwitch {
                checked: forkRow.modelData.enabled
                busy: forks.busySlug !== ""
                enabled: Model.switchable(forkRow.modelData)
                foreground: root.foreground
                Layout.alignment: Qt.AlignVCenter
                onToggled: forks.setEnabled(forkRow.modelData.slug, !forkRow.modelData.enabled)
              }
            }
          }

          Text {
            textFormat: Text.PlainText
            visible: forks.forks.length === 0 || forks.status !== "ok"
            width: parent.width
            text: Model.emptyText(forks.status, forks.loading)
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
          }

          Column {
            id: cadenceSection
            visible: forks.status === "ok" && forks.enabledCount > 0
            width: parent.width
            spacing: Style.space(4)

            Text {
              textFormat: Text.PlainText
              text: "Cadence, for all forks"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            RowLayout {
              width: cadenceSection.width
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                text: "Sync every"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              TextField {
                id: daysField
                Layout.preferredWidth: Style.space(48)
                text: String(forks.cadence.syncEveryDays)
                inputMethodHints: Qt.ImhDigitsOnly
                validator: IntValidator { bottom: 0; top: 99 }
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                onEditingFinished: if (text !== String(forks.cadence.syncEveryDays)) forks.setCadence(text, hoursField.text)
              }

              Text {
                textFormat: Text.PlainText
                text: "days · run every"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              TextField {
                id: hoursField
                Layout.preferredWidth: Style.space(48)
                text: String(forks.cadence.runEveryHours)
                inputMethodHints: Qt.ImhDigitsOnly
                validator: IntValidator { bottom: 0; top: 99 }
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                onEditingFinished: if (text !== String(forks.cadence.runEveryHours)) forks.setCadence(daysField.text, text)
              }

              Text {
                textFormat: Text.PlainText
                text: "hours (1, 2, 3, 4, 6, 8, 12, 24)"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: forks.cadenceNote !== ""
              width: cadenceSection.width
              text: forks.cadenceNote
              color: forks.cadenceFailed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          Column {
            id: updatesSection
            visible: forks.status === "ok" && forks.enabledCount > 0 && forks.updates !== null
            width: parent.width
            spacing: Style.space(4)

            Text {
              textFormat: Text.PlainText
              text: "Updates, for all forks"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            RowLayout {
              width: updatesSection.width
              spacing: Style.space(8)

              ColumnLayout {
                Layout.fillWidth: true
                spacing: Style.space(1)

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: "Update my machines after a merge"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  elide: Text.ElideRight
                }

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: "After each run, Omarchy plugins installed from a fork update, and clean clones on its default branch fast-forward; any other copy is left alone"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }
              }

              ToggleSwitch {
                checked: !!forks.updates && forks.updates.enabled === true
                foreground: root.foreground
                Layout.alignment: Qt.AlignTop
                onToggled: forks.setUpdates(!(forks.updates && forks.updates.enabled))
              }
            }

            RowLayout {
              width: updatesSection.width
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: Model.foldersText(forks.updates)
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Button {
                text: root.foldersEditing ? "Done" : "Change"
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                tooltipText: "Folders with your clones, comma separated; empty restores the usual places"
                Layout.alignment: Qt.AlignTop
                onClicked: root.foldersEditing = !root.foldersEditing
              }
            }

            TextField {
              visible: root.foldersEditing
              width: updatesSection.width
              text: Model.foldersField(forks.updates)
              placeholderText: "~/Work, /srv/code"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              onEditingFinished: if (text.trim() !== Model.foldersField(forks.updates)) forks.setFolders(text)
            }

            Text {
              textFormat: Text.PlainText
              visible: forks.updatesNote !== ""
              width: updatesSection.width
              text: forks.updatesNote
              color: forks.updatesFailed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Text {
              textFormat: Text.PlainText
              text: "Other machines"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            RowLayout {
              width: updatesSection.width
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: "Also keep machines without the plugin updated (they need python3, git and ssh)"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Button {
                text: root.addingMachine ? "Done" : "Add a machine"
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                tooltipText: "The runner updates its copies of the forks over ssh after each merge; nothing is installed there"
                Layout.alignment: Qt.AlignTop
                onClicked: {
                  root.addingMachine = !root.addingMachine
                  if (root.addingMachine)
                    forks.loadPeers()
                }
              }
            }

            Flow {
              visible: root.addingMachine
              width: updatesSection.width
              spacing: Style.space(6)

              Repeater {
                model: root.addingMachine ? Model.peerChoices(forks.peers, forks.runner, forks.updates) : []

                Button {
                  required property var modelData
                  text: modelData.name + " · " + modelData.os + (modelData.online ? "" : " · offline")
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  fontSize: Style.font.caption
                  enabled: forks.otherBusy === ""
                  tooltipText: "Check " + modelData.target + " over ssh, add it and update its copies now"
                  onClicked: forks.changeMachine("add", modelData.target)
                }
              }
            }

            RowLayout {
              visible: root.addingMachine
              width: updatesSection.width
              spacing: Style.space(8)

              TextField {
                id: otherHostField
                Layout.fillWidth: true
                placeholderText: "ssh host (user@host)"
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                onAccepted: if (text.trim() !== "") forks.changeMachine("add", text.trim())
              }

              Button {
                text: "Add"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                enabled: forks.otherBusy === "" && otherHostField.text.trim() !== ""
                tooltipText: "Check this ssh host, add it and update its copies now"
                onClicked: forks.changeMachine("add", otherHostField.text.trim())
              }
            }

            Repeater {
              model: Model.otherMachineRows(forks.updates, Date.now())

              ColumnLayout {
                id: otherRow
                required property var modelData
                width: updatesSection.width
                spacing: Style.space(1)

                RowLayout {
                  Layout.fillWidth: true
                  spacing: Style.space(8)

                  Text {
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    text: otherRow.modelData.target + " · " + otherRow.modelData.line
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }

                  Button {
                    text: "Remove"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    enabled: forks.otherBusy === ""
                    tooltipText: "Stop keeping " + otherRow.modelData.target + " updated; its copies stay as they are"
                    Layout.alignment: Qt.AlignTop
                    onClicked: forks.changeMachine("remove", otherRow.modelData.target)
                  }
                }

                Repeater {
                  model: otherRow.modelData.rows

                  Text {
                    required property var modelData
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    text: modelData.text
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }
                }
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: forks.otherNote !== ""
              width: updatesSection.width
              text: forks.otherNote
              color: forks.otherFailed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          Column {
            id: agentSection
            visible: forks.status === "ok" && forks.agent !== null
            width: parent.width
            spacing: Style.space(4)

            Text {
              textFormat: Text.PlainText
              text: "Agent, for all forks"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              textFormat: Text.PlainText
              visible: Model.noAgent(forks.agent)
              width: agentSection.width
              text: "No agent installed: conflicts wait for you"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Repeater {
              model: agentSection.visible ? Model.agentChoices(forks.agent) : []

              RowLayout {
                id: agentRow
                required property var modelData
                width: agentSection.width
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  text: agentRow.modelData.current ? "●" : "○"
                  color: agentRow.modelData.current ? root.foreground : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }

                Button {
                  visible: !agentRow.modelData.custom
                  text: agentRow.modelData.title
                  bordered: agentRow.modelData.current
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  tooltipText: agentRow.modelData.hint
                  onClicked: if (!agentRow.modelData.current) forks.setAgent(agentRow.modelData.id)
                }

                ColumnLayout {
                  visible: agentRow.modelData.custom
                  Layout.fillWidth: true
                  spacing: Style.space(2)

                  Text {
                    textFormat: Text.PlainText
                    text: "Custom command"
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }

                  TextField {
                    id: customField
                    Layout.fillWidth: true
                    text: Model.customCommand(forks.agent)
                    placeholderText: "my-job --task {prompt} --files {files}"
                    color: root.foreground
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    onEditingFinished: if (text.trim() !== "" && text !== Model.customCommand(forks.agent)) forks.setCustomAgent(text)
                  }

                  Text {
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    text: Model.PLACEHOLDERS
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    wrapMode: Text.WordWrap
                  }
                }

                Item { visible: !agentRow.modelData.custom; Layout.fillWidth: true }
              }
            }

            Tuning {
              service: forks
              owner: root
              width: agentSection.width
            }

            Text {
              textFormat: Text.PlainText
              width: agentSection.width
              text: Model.instructionsText(forks.agent)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Row {
              spacing: Style.space(8)

              Button {
                text: "Edit instructions"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                tooltipText: "Open your copy of the agent's instructions in your editor"
                onClicked: forks.instructions("edit")
              }

              Button {
                visible: forks.agent !== null && forks.agent.instructions === "user"
                text: "Reset to shipped"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                tooltipText: "Remove your copy and use the shipped instructions"
                onClicked: { root.resetReview = false; root.resetConfirmOpen = true }
              }
            }

            RowLayout {
              width: agentSection.width
              spacing: Style.space(8)

              Text {
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: "Review the agent's merge"
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                elide: Text.ElideRight
              }

              ToggleSwitch {
                checked: forks.review === null || forks.review.enabled !== false
                foreground: root.foreground
                onToggled: forks.setReview(!(forks.review === null || forks.review.enabled !== false))
              }
            }

            Column {
              id: reviewSection
              visible: forks.review !== null && forks.review.enabled !== false
              width: agentSection.width
              spacing: Style.space(4)

              Text {
                textFormat: Text.PlainText
                width: reviewSection.width
                text: "A second agent reviews each merge the agent pushes; its findings go back to the agent until it is clean"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Repeater {
                model: reviewSection.visible ? Model.reviewChoices(forks.review, forks.agent) : []

                RowLayout {
                  id: reviewerRow
                  required property var modelData
                  width: reviewSection.width
                  spacing: Style.space(8)

                  Text {
                    textFormat: Text.PlainText
                    text: reviewerRow.modelData.current ? "●" : "○"
                    color: reviewerRow.modelData.current ? root.foreground : root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                  }

                  Button {
                    visible: !reviewerRow.modelData.custom
                    text: reviewerRow.modelData.title
                    bordered: reviewerRow.modelData.current
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    tooltipText: reviewerRow.modelData.hint
                    onClicked: if (!reviewerRow.modelData.current) forks.setReviewer(reviewerRow.modelData.id)
                  }

                  ColumnLayout {
                    visible: reviewerRow.modelData.custom
                    Layout.fillWidth: true
                    spacing: Style.space(2)

                    Text {
                      textFormat: Text.PlainText
                      text: "Custom command"
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                    }

                    TextField {
                      Layout.fillWidth: true
                      text: Model.reviewCustom(forks.review)
                      placeholderText: "my-review --task {prompt} --verdict {verdict}"
                      color: root.foreground
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      onEditingFinished: if (text.trim() !== "" && text !== Model.reviewCustom(forks.review)) forks.setCustomReviewer(text)
                    }

                    Text {
                      textFormat: Text.PlainText
                      Layout.fillWidth: true
                      text: Model.REVIEW_PLACEHOLDERS
                      color: root.dim
                      font.family: root.fontFamily
                      font.pixelSize: Style.font.caption
                      wrapMode: Text.WordWrap
                    }
                  }

                  Item { visible: !reviewerRow.modelData.custom; Layout.fillWidth: true }
                }
              }

              Tuning {
                service: forks
                owner: root
                forReview: true
                width: reviewSection.width
              }

              Text {
                textFormat: Text.PlainText
                width: reviewSection.width
                text: "A model of another family than the resolver's gives a second opinion"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Row {
                spacing: Style.space(4)

                Text {
                  textFormat: Text.PlainText
                  anchors.verticalCenter: parent.verticalCenter
                  text: "Rounds"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }

                Repeater {
                  model: [1, 2, 3, 4, 5]

                  Button {
                    required property int modelData
                    text: String(modelData)
                    bordered: forks.review !== null && forks.review.rounds === modelData
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    tooltipText: "Review rounds before the fork needs you"
                    onClicked: if (forks.review === null || forks.review.rounds !== modelData) forks.setReviewRounds(modelData)
                  }
                }
              }

              Text {
                textFormat: Text.PlainText
                width: reviewSection.width
                text: forks.review !== null && forks.review.instructions === "user"
                  ? "Your own review instructions are in use" : "The shipped review instructions are in use"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Row {
                spacing: Style.space(8)

                Button {
                  text: "Edit review instructions"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  tooltipText: "Open your copy of the reviewer's instructions in your editor"
                  onClicked: forks.instructions("edit", true)
                }

                Button {
                  visible: forks.review !== null && forks.review.instructions === "user"
                  text: "Reset to shipped"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  tooltipText: "Remove your copy and use the shipped review instructions"
                  onClicked: { root.resetReview = true; root.resetConfirmOpen = true }
                }
              }
            }

            RowLayout {
              width: agentSection.width
              spacing: Style.space(8)

              ColumnLayout {
                Layout.fillWidth: true
                spacing: Style.space(1)

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: "Recommended fork conventions (recommended)"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.bodySmall
                  elide: Text.ElideRight
                }

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: Model.conventionsText(forks.skills)
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }

                Repeater {
                  model: agentSection.visible ? Model.skillRows(forks.skills, Quickshell.env("HOME")) : []

                  Text {
                    required property var modelData
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    text: modelData.text
                    color: root.dim
                    font.family: root.fontFamily
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideMiddle
                  }
                }
              }

              ToggleSwitch {
                checked: forks.conventions
                foreground: root.foreground
                Layout.alignment: Qt.AlignTop
                onToggled: forks.setConventions(!forks.conventions)
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: forks.agentNote !== ""
              width: agentSection.width
              text: forks.agentNote
              color: forks.agentFailed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          Column {
            id: machineSection
            width: parent.width
            spacing: Style.space(4)

            Text {
              textFormat: Text.PlainText
              text: "Machine that runs the maintenance"
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
            }

            Repeater {
              model: Model.machineRows(forks.machines, forks.runner)

              RowLayout {
                id: machineRow
                required property var modelData
                width: machineSection.width
                spacing: Style.space(8)
                opacity: machineRow.modelData.online ? 1 : 0.5

                Text {
                  textFormat: Text.PlainText
                  text: machineRow.modelData.current ? "●" : "○"
                  color: machineRow.modelData.current ? root.foreground : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                }

                Button {
                  text: machineRow.modelData.name + (machineRow.modelData.self ? " (this machine)" : "")
                    + (machineRow.modelData.online ? "" : " · offline")
                  bordered: machineRow.modelData.current
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  enabled: forks.choosing === ""
                  tooltipText: machineRow.modelData.self ? "Run the maintenance here"
                    : "Set it up on " + machineRow.modelData.target + " over ssh and run it there"
                  onClicked: if (!machineRow.modelData.current) forks.chooseRunner(machineRow.modelData.target)
                }

                Item { Layout.fillWidth: true }
              }
            }

            RowLayout {
              width: machineSection.width
              spacing: Style.space(8)

              TextField {
                id: hostField
                Layout.fillWidth: true
                placeholderText: "Other ssh host (user@host)"
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                onAccepted: if (text.trim() !== "") forks.chooseRunner(text.trim())
              }

              Button {
                text: "Use"
                bordered: true
                foreground: root.foreground
                fontFamily: root.fontFamily
                enabled: forks.choosing === "" && hostField.text.trim() !== ""
                tooltipText: "Set it up on this ssh host and run it there"
                onClicked: forks.chooseRunner(hostField.text.trim())
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: forks.machineNote !== ""
              width: machineSection.width
              text: forks.machineNote
              color: forks.machineFailed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          Button {
            visible: forks.status === "ok"
            text: "Run now"
            bordered: true
            foreground: root.foreground
            fontFamily: root.fontFamily
            enabled: forks.enabledCount > 0 && !forks.runStarted
            tooltipText: forks.enabledCount > 0 ? "Open the sync PRs of the forks that are switched on" : "Switch a fork on first"
            onClicked: forks.runNow()
          }

          Text {
            textFormat: Text.PlainText
            visible: forks.runStarted
            width: parent.width
            text: "Started. The sync PRs show up on GitHub."
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }
        }
      }

      ConfirmDialog {
        anchors.fill: parent
        z: 10
        opened: root.resetConfirmOpen
        message: root.resetReview ? "Remove your review instructions and use the shipped ones?"
          : "Remove your instructions and use the shipped ones?"
        confirmText: "Reset"
        foreground: root.foreground
        fontFamily: root.fontFamily
        onCanceled: root.resetConfirmOpen = false
        onConfirmed: {
          root.resetConfirmOpen = false
          forks.instructions("reset", root.resetReview)
        }
      }

      // The review findings of a fork, as text: a popup over the panel, closed with its button or Escape.
      Rectangle {
        anchors.fill: parent
        z: 10
        visible: root.findingsText !== ""
        color: Color.background

        MouseArea { anchors.fill: parent }

        ColumnLayout {
          anchors.fill: parent
          anchors.margins: Style.space(12)
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            text: "Review findings"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }

          Flickable {
            id: findingsFlick
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: width
            contentHeight: findingsBody.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            TextEdit {
              id: findingsBody
              width: findingsFlick.width
              readOnly: true
              selectByMouse: true
              textFormat: TextEdit.PlainText
              text: root.findingsText
              color: root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: TextEdit.Wrap
            }
          }

          Button {
            Layout.alignment: Qt.AlignRight
            text: "Close"
            bordered: true
            foreground: root.foreground
            fontFamily: root.fontFamily
            onClicked: root.findingsText = ""
          }
        }
      }
    }
  }
}

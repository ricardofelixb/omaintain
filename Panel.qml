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
  moduleName: "ricardofelixb.omaintain"
  ipcTarget: "ricardofelixb.omaintain"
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
    if (!opened) return
    forks.skillsDue = true
    forks.forgetListings()  // the Agent section lists the roles' models again
    forks.refresh(true)
    forks.loadMachines()
    view.flipped = false
    view.front = "forks"
    view.offOpen = false
    root.expandedSlug = ""
    frontFlick.contentY = 0
    Qt.callLater(function() { keyCatcher.forceActiveFocus() })
  }

  Service { id: forks }

  // A fork's row, with its strip under it; the Forks tab's rows, those on and those folded away alike.
  Component {
    id: forkRowComponent

    ColumnLayout {
      id: forkRow
      required property string modelData
      readonly property var fork: Model.forkOf(root.listed, modelData)
      readonly property bool expanded: fork.enabled && root.expandedSlug === modelData
      readonly property string pendingReview: forks.reviewActionFor(modelData)
      width: front.width
      spacing: Style.space(2)
      opacity: (Model.switchable(fork) ? 1 : 0.5) * (forks.unreachable ? 0.5 : 1)

      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(8)

        // A click on a switched-on fork's row opens its strip, and closes it.
        RowLayout {
          Layout.fillWidth: true
          spacing: Style.space(8)

          TapHandler {
            enabled: forkRow.fork.enabled
            onTapped: {
              forks.forkNote = ""
              root.expandedSlug = forkRow.expanded ? "" : forkRow.modelData
            }
          }

          HoverHandler {
            enabled: forkRow.fork.enabled
            cursorShape: Qt.PointingHandCursor
          }

          ColumnLayout {
            Layout.fillWidth: true
            spacing: Style.space(1)

            Text {
              textFormat: Text.PlainText
              Layout.fillWidth: true
              text: Model.shortName(forkRow.fork.slug)
              color: forkRow.fork.enabled ? root.foreground : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              elide: Text.ElideRight
            }

            Text {
              textFormat: Text.PlainText
              Layout.fillWidth: true
              visible: text !== ""
              text: forkRow.pendingReview === "" ? Model.statusText(forkRow.fork, Date.now())
                : forks.reviewActionLabel(forkRow.pendingReview, forkRow.modelData)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }
          }

          Text {
            textFormat: Text.PlainText
            visible: forkRow.fork.enabled
            text: forkRow.expanded ? "󰅃" : "󰅀"
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            Layout.alignment: Qt.AlignVCenter
          }
        }

        ToggleSwitch {
          checked: forkRow.fork.enabled
          enabled: Model.switchable(forkRow.fork)
          foreground: root.foreground
          Layout.alignment: Qt.AlignVCenter
          onToggled: forks.setEnabled(forkRow.fork.slug, !forkRow.fork.enabled)
        }
      }

      RowLayout {
        visible: Model.agentText(forkRow.fork) !== ""
        Layout.fillWidth: true
        spacing: Style.space(8)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: Model.agentText(forkRow.fork)
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        Button {
          visible: Model.agentLog(forkRow.fork) !== ""
          text: "Open log"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: forks.openLog(Model.agentLog(forkRow.fork))
        }

        Button {
          visible: Model.reviewFindings(forkRow.fork) !== ""
          text: "Show findings"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: root.findingsText = Model.reviewFindings(forkRow.fork)
        }
      }

      RowLayout {
        visible: Model.checkText(forkRow.fork) !== ""
        Layout.fillWidth: true
        spacing: Style.space(8)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: Model.checkText(forkRow.fork)
          color: root.urgent  // only a failed or timed-out check has this row
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        Button {
          visible: Model.checkLog(forkRow.fork) !== ""
          text: "Open log"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: forks.openLog(Model.checkLog(forkRow.fork))
        }
      }

      // The fork's strip: its sync PR, a sync now, its copies, what runs after an update and its own settings.
      Loader {
        active: forkRow.expanded
        visible: active
        Layout.fillWidth: true
        Layout.topMargin: Style.space(4)
        Layout.bottomMargin: Style.space(4)

        sourceComponent: ColumnLayout {
          id: strip
          readonly property var copyNote: Model.localCopyNote(forkRow.fork, Quickshell.env("HOME"), forks.localCopies)
          spacing: Style.space(6)

          RowLayout {
            spacing: Style.space(8)

            Button {
              text: Model.prText(forkRow.fork.pr)
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              visible: !!forkRow.fork.pr && Model.safeUrl(forkRow.fork.pr.url) !== ""
              onClicked: root.browse(forkRow.fork.pr.url)
            }

            Button {
              id: syncButton
              readonly property string slug: forkRow.modelData
              text: forks.syncingSlug === slug && forkRow.pendingReview === "" ? "Syncing…" : "Sync now"
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              enabled: forks.canSync(slug)
              onClicked: forks.syncNow(syncButton.slug)
            }
          }

          ReviewActions {
            slug: forkRow.modelData
            visible: Model.stoppedReview(forkRow.fork) || forkRow.pendingReview !== ""
          }

          ReviewFeedback {
            Layout.fillWidth: true
            visible: text !== "" && forks.reviewActionNoteSlug === forkRow.modelData
          }

          Button {
            visible: strip.copyNote.summary !== ""
            text: strip.copyNote.summary
            foreground: root.foreground
            fontFamily: root.fontFamily
            fontSize: Style.font.caption
            onClicked: root.copiesSlug = root.copiesSlug === forkRow.modelData ? "" : forkRow.modelData
          }

          Repeater {
            model: root.copiesSlug === forkRow.modelData ? strip.copyNote.rows : []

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

          Text {
            textFormat: Text.PlainText
            text: "After an update, run"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }

          TextField {
            readonly property string saved: String(forkRow.fork.updateCommand || "")
            Layout.fillWidth: true
            text: saved
            placeholderText: "Nothing, or e.g. make install"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            onEditingFinished: if (text.trim() !== saved) forks.setUpdateCommand(forkRow.modelData, text)
          }

          Repeater {
            model: Model.forkSettingRows(forkRow.fork)

            SettingRow {
              required property var modelData
              owner: root
              Layout.fillWidth: true
              title: modelData.title
              subtitle: modelData.subtitle
              checked: modelData.on
              onFlipped: forks.setForkSetting(forkRow.modelData, modelData, !modelData.on)
            }
          }

          TextField {
            readonly property string saved: String(forkRow.fork.checkCommand || "")
            visible: forkRow.fork.localChecks === true
            Layout.fillWidth: true
            text: saved
            placeholderText: "The check command, e.g. make test"
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            onEditingFinished: if (text.trim() !== saved) forks.setCheckCommand(forkRow.modelData, text)
          }

          Text {
            textFormat: Text.PlainText
            visible: forks.forkNote !== ""
            Layout.fillWidth: true
            text: forks.forkNote
            color: forks.forkFailed ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }
        }
      }
    }
  }

  // An upkeep repo's row, as a fork's: its switch, its name, the line from its last loop, and its strip when it is on.
  Component {
    id: upkeepRowComponent

    ColumnLayout {
      id: upkeepRow
      required property string modelData
      readonly property var repo: Model.forkOf(forks.upkeepRepos, modelData)
      readonly property var run: repo.enabled && repo.run ? repo.run : null
      readonly property bool expanded: repo.enabled && root.expandedSlug === modelData
      readonly property bool needsYou: !!run && run.phase === "needs-you"
      readonly property string prUrl: !!run && !!run.pr ? Model.upkeepUrl(repo) : ""
      readonly property string logText: !!run ? String(run.log || "") : ""  // shown whatever its characters
      readonly property string logPath: Model.plainPath(logText)  // opened in an editor only when plain
      readonly property bool prDone: !!run && (run.phase === "draft" || run.phase === "merged" || run.phase === "closed")
      width: front.width
      spacing: Style.space(2)
      opacity: forks.unreachable ? 0.5 : 1

      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(8)

        // A click on a switched-on repo's row opens its strip, and closes it.
        RowLayout {
          Layout.fillWidth: true
          spacing: Style.space(8)

          TapHandler {
            enabled: upkeepRow.repo.enabled
            onTapped: root.expandedSlug = upkeepRow.expanded ? "" : upkeepRow.modelData
          }

          HoverHandler {
            enabled: upkeepRow.repo.enabled
            cursorShape: Qt.PointingHandCursor
          }

          ColumnLayout {
            Layout.fillWidth: true
            spacing: Style.space(1)

            Text {
              textFormat: Text.PlainText
              Layout.fillWidth: true
              text: Model.shortName(upkeepRow.repo.slug)
              color: upkeepRow.repo.enabled ? root.foreground : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              elide: Text.ElideRight
            }

            RowLayout {
              Layout.fillWidth: true
              visible: line.text !== ""
              spacing: Style.space(8)

              Text {
                id: line
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: Model.upkeepLine(upkeepRow.repo, forks.upkeep ? forks.upkeep.schedule : null)
                color: upkeepRow.needsYou ? root.urgent : root.dim  // a run that needs the user is the urgent one
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }

              Button {
                visible: upkeepRow.prDone && upkeepRow.prUrl !== ""
                text: "Open PR"
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                onClicked: root.browse(upkeepRow.prUrl)
              }
            }
          }

          Text {
            textFormat: Text.PlainText
            visible: upkeepRow.repo.enabled
            text: upkeepRow.expanded ? "󰅃" : "󰅀"
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            Layout.alignment: Qt.AlignVCenter
          }
        }

        ToggleSwitch {
          checked: upkeepRow.repo.enabled
          foreground: root.foreground
          Layout.alignment: Qt.AlignVCenter
          onToggled: forks.setUpkeep(upkeepRow.repo.slug, !upkeepRow.repo.enabled)
        }
      }

      // The repo's strip: how its PRs are finished, a run now, its PR and its log.
      Loader {
        active: upkeepRow.expanded
        visible: active
        Layout.fillWidth: true
        Layout.topMargin: Style.space(4)
        Layout.bottomMargin: Style.space(4)

        sourceComponent: ColumnLayout {
          spacing: Style.space(6)

          SettingRow {
            owner: root
            Layout.fillWidth: true
            title: "Merge when checks pass"
            subtitle: "On squash-merges the PR; off leaves a draft PR for you"
            checked: upkeepRow.repo.merge === true
            onFlipped: forks.setUpkeepMerge(upkeepRow.modelData, !(upkeepRow.repo.merge === true))
          }

          RowLayout {
            spacing: Style.space(8)

            Button {
              text: forks.syncingSlug === upkeepRow.modelData ? "Running…" : "Run now"
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              enabled: forks.canRunUpkeep(upkeepRow.modelData)
              onClicked: forks.runUpkeep(upkeepRow.modelData)
            }

            Button {
              visible: upkeepRow.prUrl !== ""
              text: "PR #" + (upkeepRow.run && upkeepRow.run.pr ? upkeepRow.run.pr.number : "")
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              onClicked: root.browse(upkeepRow.prUrl)
            }

            Button {
              visible: upkeepRow.logPath !== ""
              text: "Open log"
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: forks.openLog(upkeepRow.logPath)
            }
          }

          TextEdit {
            readOnly: true
            selectByMouse: true
            textFormat: TextEdit.PlainText
            visible: upkeepRow.logText !== ""
            Layout.fillWidth: true
            text: upkeepRow.logText
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: TextEdit.WrapAnywhere
          }
        }
      }
    }
  }

  property bool resetConfirmOpen: false
  property bool resetReview: false  // the reset asked for is of the reviewer's instructions
  property string expandedSlug: ""  // the fork whose strip is open under its row
  property string copiesSlug: ""  // the fork whose copies are listed one by one
  property bool foldersEditing: false
  property bool addingMachine: false  // "Add a machine" open: the tailnet's peers and an ssh host field
  property string findingsText: ""  // the review findings on show in their popup; empty while it is closed

  // A switch with its name, and a line under it when the name alone doesn't say what it does.
  component SettingRow: RowLayout {
    id: setting
    // Inline components don't see the panel's ids: it is handed in.
    property var owner: null
    property string title: ""
    property string subtitle: ""
    property bool checked: false
    signal flipped()
    spacing: Style.space(8)

    ColumnLayout {
      Layout.fillWidth: true
      spacing: Style.space(1)

      Text {
        textFormat: Text.PlainText
        Layout.fillWidth: true
        text: setting.title
        color: setting.owner.foreground
        font.family: setting.owner.fontFamily
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
      }

      Text {
        textFormat: Text.PlainText
        visible: setting.subtitle !== ""
        Layout.fillWidth: true
        text: setting.subtitle
        color: setting.owner.dim
        font.family: setting.owner.fontFamily
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }
    }

    ToggleSwitch {
      checked: setting.checked
      foreground: setting.owner.foreground
      Layout.alignment: Qt.AlignVCenter
      onToggled: setting.flipped()
    }
  }

  // A role's harness: a preset found on the runner, the resolver's own (for the reviewer), or a custom command, which
  // shows its field once picked.
  component Harness: ColumnLayout {
    id: harness
    // Inline components don't see the panel's ids: it and its service are handed in.
    property var service: null
    property var owner: null
    property bool forReview: false
    property bool forUpkeep: false  // the upkeep agent's, saved through `upkeep agent`
    property bool customPicked: false
    readonly property var choices: !service ? [] : forReview ? Model.reviewChoices(service.review, service.agent)
      : Model.agentChoices(forUpkeep ? service.upkeepAgent : service.agent)
    readonly property string current: {
      for (var i = 0; i < choices.length; i++)
        if (choices[i].current) return choices[i].custom ? "custom" : choices[i].id
      return ""
    }
    readonly property string customText: !service ? "" : forReview ? Model.reviewCustom(service.review)
      : Model.customCommand(forUpkeep ? service.upkeepAgent : service.agent)
    spacing: Style.space(4)

    Dropdown {
      id: harnessList
      Layout.fillWidth: true
      label: harness.forReview ? "Reviewer" : ""
      showLabel: harness.forReview
      fontFamily: harness.owner.fontFamily
      value: harness.customPicked ? "custom" : harness.current
      options: harness.choices.map(function(choice) {
        return { value: choice.custom ? "custom" : choice.id, label: choice.title }
      })
      onChanged: function(value) {
        harness.customPicked = value === "custom"
        if (value !== "custom" && value !== harness.current) {
          if (harness.forReview) harness.service.setReviewer(value)
          else if (harness.forUpkeep) harness.service.setUpkeepAgent(value)
          else harness.service.setAgent(value)
        }
        harnessList.value = Qt.binding(function() { return harness.customPicked ? "custom" : harness.current })
      }
    }

    TextField {
      visible: harness.customPicked || harness.current === "custom"
      Layout.fillWidth: true
      text: harness.customText
      placeholderText: harness.forReview ? "my-review --task {prompt} --verdict {verdict}" : "my-job --task {prompt} --files {files}"
      color: harness.owner.foreground
      font.family: harness.owner.fontFamily
      font.pixelSize: Style.font.caption
      onEditingFinished: {
        if (text.trim() === "" || text === harness.customText) return
        if (harness.forReview) harness.service.setCustomReviewer(text)
        else if (harness.forUpkeep) harness.service.setUpkeepCustomAgent(text)
        else harness.service.setCustomAgent(text)
      }
    }

    Text {
      textFormat: Text.PlainText
      visible: harness.customPicked || harness.current === "custom"
      Layout.fillWidth: true
      text: harness.forReview ? Model.REVIEW_PLACEHOLDERS : Model.PLACEHOLDERS
      color: harness.owner.dim
      font.family: harness.owner.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
    }
  }

  // A role's model and effort, under its harness: lists of what the harness offers, a typed model where it lists none,
  // no effort where it has no effort control or the model carries its level; a custom command's {model} and {effort}.
  component Tuning: ColumnLayout {
    id: tuning
    // Inline components don't see the panel's ids: it and its service are handed in.
    property var service: null
    property var owner: null
    property bool forReview: false
    property bool forUpkeep: false  // the upkeep agent's, saved through `upkeep agent`
    readonly property var role: tuning.service ? Model.tuningOf(forUpkeep ? tuning.service.upkeepAgent : tuning.service.agent,
      tuning.service.review, forReview) : null
    readonly property var held: role && role.preset !== "" ? tuning.service.listings[role.preset] : undefined
    readonly property var listing: typeof held === "object" && held !== null ? held : null
    readonly property string model: role ? role.model : ""
    readonly property string effort: role ? role.effort : ""
    readonly property var levels: Model.effortLevels(listing, model)
    visible: role !== null
    spacing: Style.space(6)

    function pick(flag, value, current) {
      if (value === (current || Model.DEFAULT)) return
      if (forUpkeep) tuning.service.setUpkeepTuning(flag, value)
      else tuning.service.setTuning(forReview, flag, value)
    }

    function fieldLabel(label, flag) {
      var saving = !tuning.service ? "" : forUpkeep ? tuning.service.upkeepAgentSaveText(flag)
        : tuning.service.agentSaveText(tuning.forReview, flag)
      return saving !== "" ? label + " · Saving…" : label
    }

    Text {
      textFormat: Text.PlainText
      visible: tuning.held === "listing"
      text: "Listing models…"
      color: tuning.owner.dim
      font.family: tuning.owner.fontFamily
      font.pixelSize: Style.font.caption
    }

    SearchableDropdown {
      id: modelList
      visible: tuning.listing !== null && tuning.listing.listed
      Layout.fillWidth: true
      label: tuning.fieldLabel("Model", "--model")
      fontFamily: tuning.owner.fontFamily
      value: tuning.model || Model.DEFAULT
      options: Model.modelOptions(tuning.listing, tuning.model)
      onChanged: function(value) {
        tuning.pick("--model", value, tuning.model)
        modelList.value = Qt.binding(function() { return tuning.model || Model.DEFAULT })
      }
    }

    Text {
      textFormat: Text.PlainText
      visible: tuning.listing !== null && !tuning.listing.listed
      text: tuning.fieldLabel("Model", "--model")
      color: tuning.owner.dim
      font.family: tuning.owner.fontFamily
      font.pixelSize: Style.font.caption
    }

    TextField {
      visible: tuning.listing !== null && !tuning.listing.listed
      Layout.fillWidth: true
      text: tuning.model
      placeholderText: "Default"
      color: tuning.owner.foreground
      font.family: tuning.owner.fontFamily
      font.pixelSize: Style.font.caption
      onEditingFinished: if (text.trim() !== tuning.model) tuning.pick("--model", text.trim() || Model.DEFAULT, tuning.model)
    }

    ButtonGroup {
      visible: tuning.listing !== null && !tuning.listing.listed && tuning.listing.suggestions.length > 0
      options: tuning.listing !== null ? tuning.listing.suggestions : []
      value: tuning.model
      foreground: tuning.owner.foreground
      fontFamily: tuning.owner.fontFamily
      fontSize: Style.font.caption
      focusable: false
      onChanged: function(value) { tuning.pick("--model", value, tuning.model) }
    }

    Dropdown {
      id: effortList
      visible: tuning.listing !== null && tuning.levels.length > 0
      Layout.fillWidth: true
      label: tuning.fieldLabel("Effort", "--effort")
      fontFamily: tuning.owner.fontFamily
      value: tuning.effort || Model.DEFAULT
      options: Model.effortOptions(tuning.listing, tuning.model)
      onChanged: function(value) {
        tuning.pick("--effort", value, tuning.effort)
        effortList.value = Qt.binding(function() { return tuning.effort || Model.DEFAULT })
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
    tooltipText: "Omaintain: " + Model.summary(forks.status, forks.forks)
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

  component ReviewFeedback: Text {
    textFormat: Text.PlainText
    visible: text !== ""
    text: forks.reviewActionNote
    color: forks.reviewActionSucceeded ? root.foreground : root.urgent
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
    wrapMode: Text.WordWrap
  }

  component ReviewActions: RowLayout {
    id: actions
    required property string slug
    spacing: Style.space(8)
    enabled: forks.canManageReview(slug)

    Button {
      text: forks.reviewActionLabel("retry", actions.slug)
      bordered: true
      foreground: root.foreground
      fontFamily: root.fontFamily
      onClicked: forks.actOnReview("retry", actions.slug)
    }

    Button {
      text: forks.reviewActionLabel("dismiss", actions.slug)
      bordered: true
      foreground: root.foreground
      fontFamily: root.fontFamily
      onClicked: forks.actOnReview("dismiss", actions.slug)
    }
  }

  // The card: the forks on its front; behind it, which the gear turns it to, the settings for all forks in tabs.
  QtObject {
    id: view
    property bool flipped: false
    property string front: "forks"  // the tab of the front: "forks" | "upkeep"
    property bool offOpen: false  // the fold of the rows that are off
    property string tab: "sync"
    // What the back shows: the fork settings' tab, or the one upkeep page.
    readonly property string section: view.front === "forks" ? tab : "upkeep"
    readonly property bool roleTab: section === "agent" || section === "review"
    readonly property bool rolesReady: forks.choosing === "" && forks.status === "ok"
      && forks.enabledCount > 0 && forks.agent !== null
      && (section !== "review" || forks.review !== null)

    function show() {
      backFlick.contentY = 0
      flipped = true
      if (view.front === "upkeep") forks.showUpkeepSettings()
    }

    // A tab of the front, one strip open at a time across both; the Upkeep tab reads its repos when first shown.
    function showFront(which, slug) {
      if (which !== view.front) offOpen = false
      view.front = which
      root.expandedSlug = slug
      if (which === "upkeep") forks.showUpkeep()
    }
  }

  // The list's rows stay while the same forks are listed in the same order, each reading its fork by slug, so that an
  // open strip and what is being typed in it outlive a listing.
  readonly property var listed: forks.status === "ok" ? forks.forks : []
  readonly property var forkRows: Model.split(listed)
  readonly property var repoRows: Model.split(forks.upkeepRepos)
  property var forkOnSlugs: []
  property var forkOffSlugs: []
  property var repoOnSlugs: []
  property var repoOffSlugs: []
  readonly property var onSlugs: view.front === "forks" ? forkOnSlugs : repoOnSlugs
  readonly property var offSlugs: view.front === "forks" ? forkOffSlugs : repoOffSlugs
  readonly property string upkeepState: forks.upkeep ? forks.upkeep.state : ""
  function slugsOf(rows, before) {
    var slugs = rows.map(function(row) { return row.slug })
    return slugs.join("\n") === before.join("\n") ? before : slugs
  }
  onForkRowsChanged: { forkOnSlugs = slugsOf(forkRows.on, forkOnSlugs); forkOffSlugs = slugsOf(forkRows.off, forkOffSlugs) }
  onRepoRowsChanged: { repoOnSlugs = slugsOf(repoRows.on, repoOnSlugs); repoOffSlugs = slugsOf(repoRows.off, repoOffSlugs) }

  // Both sides of the card take hover, so a tooltip shows only on the side in view.
  readonly property bool backShown: view.flipped

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(440))
    contentHeight: panel.fittedContentHeight(view.flipped ? back.implicitHeight : front.implicitHeight, Style.space(560))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: {
        if (root.resetConfirmOpen) root.resetConfirmOpen = false
        else if (root.findingsText !== "") root.findingsText = ""
        else if (view.flipped) view.flipped = false
        else if (root.expandedSlug !== "") root.expandedSlug = ""
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(text) { if (text === "r" || text === "R") forks.refresh(true) }

      Flipable {
        id: card
        anchors.fill: parent

        transform: Rotation {
          origin.x: card.width / 2
          origin.y: card.height / 2
          axis { x: 0; y: 1; z: 0 }
          angle: view.flipped ? 180 : 0
          Behavior on angle { NumberAnimation { duration: Style.duration(260); easing.type: Easing.InOutCubic } }
        }

        front: Flickable {
          id: frontFlick
          anchors.fill: parent
          contentWidth: width
          contentHeight: front.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          flickableDirection: Flickable.VerticalFlick
          interactive: contentHeight > height
          ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

          Column {
            id: front
            width: frontFlick.width
            spacing: Style.space(10)

            PanelHero {
              width: parent.width
              title: "Omaintain"
              meta: view.front === "upkeep" ? Model.upkeepSummary(root.upkeepState, forks.upkeepRepos) : Model.summary(forks.status, forks.forks)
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
              trailingControl: Component {
                PanelActionButton {
                  iconText: "󰒓"
                  tooltipText: "Settings"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: view.show()
                }
              }
            }

            Row {
              spacing: Style.space(8)

              Repeater {
                model: [{ id: "forks", title: "Forks" }, { id: "upkeep", title: "Upkeep" }]

                Button {
                  required property var modelData
                  text: modelData.title
                  bordered: view.front === modelData.id
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: view.showFront(modelData.id, "")
                }
              }
            }

            Text {
              textFormat: Text.PlainText
              visible: forks.unreachable
              width: parent.width
              text: Model.runnerText(forks.runnerName, true, forks.unreachableSince)
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            // The engine's words are shown as they come, never as rich text.
            Text {
              textFormat: Text.PlainText
              visible: text !== ""
              width: parent.width
              text: forks.error || (forks.settingFailed ? forks.settingNote : "")
                || (view.front === "upkeep" && forks.upkeepFailed ? forks.upkeepNote : "")
                || (view.front === "upkeep" && forks.upkeepRepos.length > 0 ? forks.upkeepError : "")
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
            }

            ReviewFeedback { width: parent.width }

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
              onClicked: forks.signIn()
            }

            Repeater {
              model: (forks.status === "ok" ? Model.needsRows(forks.forks) : []).concat(Model.upkeepNeeds(forks.upkeep))

              RowLayout {
                id: needRow
                required property var modelData
                width: front.width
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
                  onClicked: root.browse(needRow.modelData.url)
                }

                Button {
                  visible: needRow.modelData.kind === "upkeep"
                  text: "Upkeep"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: view.showFront("upkeep", needRow.modelData.slug)
                }

                ReviewActions {
                  slug: needRow.modelData.slug
                  visible: needRow.modelData.stoppedReview
                }
              }
            }

            // The rows that are on, then the fold of those that are off, closed until it is clicked. Both tabs share them.
            Repeater {
              model: root.onSlugs
              delegate: view.front === "forks" ? forkRowComponent : upkeepRowComponent
            }

            Item {
              id: offFold
              visible: root.offSlugs.length > 0
              width: front.width
              height: visible ? offFoldRow.implicitHeight : 0

              RowLayout {
                id: offFoldRow
                width: parent.width
                spacing: Style.space(8)

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: "Off " + root.offSlugs.length
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                }

                Text {
                  textFormat: Text.PlainText
                  text: view.offOpen ? "󰅃" : "󰅀"
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                }
              }

              TapHandler { onTapped: view.offOpen = !view.offOpen }
              HoverHandler { cursorShape: Qt.PointingHandCursor }
            }

            Repeater {
              model: view.offOpen ? root.offSlugs : []
              delegate: view.front === "forks" ? forkRowComponent : upkeepRowComponent
            }

            Text {
              textFormat: Text.PlainText
              visible: view.front === "forks" ? (forks.forks.length === 0 || forks.status !== "ok")
                : forks.upkeepRepos.length === 0
              width: parent.width
              text: view.front === "forks" ? Model.emptyText(forks.status, forks.loading)
                : forks.upkeepError || (forks.upkeep === null ? "Reading your repos…"
                  : root.upkeepState === "ok" ? "You have no repos of your own on GitHub yet." : forks.upkeep.message)
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              horizontalAlignment: Text.AlignHCenter
              wrapMode: Text.WordWrap
            }
          }
        }

        back: Flickable {
          id: backFlick
          anchors.fill: parent
          contentWidth: width
          contentHeight: back.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          flickableDirection: Flickable.VerticalFlick
          interactive: contentHeight > height
          ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

          Column {
            id: back
            width: backFlick.width
            spacing: Style.space(10)

            PanelHero {
              width: parent.width
              title: view.front === "upkeep" ? "Upkeep settings" : "Fork settings"
              foreground: root.foreground
              fontFamily: root.fontFamily
              iconComponent: Component {
                Text {
                  textFormat: Text.PlainText
                  text: "󰒓"
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.display
                  horizontalAlignment: Text.AlignHCenter
                  verticalAlignment: Text.AlignVCenter
                }
              }
              trailingControl: Component {
                PanelActionButton {
                  iconText: "󰅖"
                  tooltipText: view.front === "upkeep" ? "Back to the repos" : "Back to the forks"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: view.flipped = false
                }
              }
            }

            // The settings of all forks, in tabs.
            ButtonGroup {
              visible: view.front === "forks"
              options: [
                { value: "sync", label: "Sync" },
                { value: "agent", label: "Agent" },
                { value: "review", label: "Review" },
                { value: "machines", label: "Machines" }
              ]
              value: view.tab
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              focusable: false
              onChanged: function(value) { view.tab = value }
            }

            PanelSeparator {
              width: parent.width
              foreground: root.foreground
            }

            Text {
              textFormat: Text.PlainText
              readonly property bool failed: view.roleTab && forks.choosing === ""
                && (forks.unreachable || (!view.rolesReady && forks.error !== ""))
              visible: view.front === "forks" && text !== ""
              width: parent.width
              text: {
                if (failed) return forks.unreachable ? "Can't reach " + forks.runnerName + "." : forks.error
                if (view.roleTab && view.rolesReady) return forks.agentSaveText(view.section === "review", "")
                return Model.settingsPlaceholder(view.section, forks.choosing, forks.runnerName, forks.status,
                  forks.loading, forks.enabledCount, view.rolesReady, forks.message)
              }
              color: failed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            // What the forks get is for all of them, so it can be chosen before the first is switched on.
            Column {
              id: switchesSide
              visible: view.section === "sync" && forks.status === "ok" && forks.settings !== null
              width: parent.width
              spacing: Style.space(10)

              Repeater {
                model: forks.settings !== null ? Model.settingRows(forks.settings) : []

                SettingRow {
                  required property var modelData
                  owner: root
                  width: switchesSide.width
                  title: modelData.title
                  subtitle: modelData.subtitle
                  checked: modelData.on
                  onFlipped: forks.setSetting(modelData.name, !modelData.on)
                }
              }

              Text {
                textFormat: Text.PlainText
                visible: forks.settingFailed
                width: switchesSide.width
                text: forks.settingNote
                color: root.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            Column {
              id: syncTab
              visible: view.section === "sync" && forks.status === "ok" && forks.enabledCount > 0
              width: parent.width
              spacing: Style.space(10)

              Dropdown {
                id: syncEvery
                width: syncTab.width
                label: "Sync"
                fontFamily: root.fontFamily
                value: forks.syncSchedule.every
                options: [{ value: "day", label: "Daily" }, { value: "week", label: "Weekly" }]
                onChanged: function(value) {
                  if (value !== forks.syncSchedule.every) forks.setSchedule("every", value)
                  syncEvery.value = Qt.binding(function() { return forks.syncSchedule.every })
                }
              }

              Dropdown {
                id: syncWeekday
                visible: forks.syncSchedule.every === "week"
                width: syncTab.width
                label: "Weekday"
                fontFamily: root.fontFamily
                value: forks.syncSchedule.weekday
                options: Model.WEEKDAYS.map(function(day) { return { value: day, label: Model.weekdayLabel(day) } })
                onChanged: function(value) {
                  if (value !== forks.syncSchedule.weekday) forks.setSchedule("weekday", value)
                  syncWeekday.value = Qt.binding(function() { return forks.syncSchedule.weekday })
                }
              }

              Dropdown {
                id: syncHour
                width: syncTab.width
                label: "Hour on the runner"
                fontFamily: root.fontFamily
                value: String(forks.syncSchedule.hour)
                options: Model.hourOptions()
                onChanged: function(value) {
                  if (value !== String(forks.syncSchedule.hour)) forks.setSchedule("hour", value)
                  syncHour.value = Qt.binding(function() { return String(forks.syncSchedule.hour) })
                }
              }

              Text {
                textFormat: Text.PlainText
                visible: forks.scheduleNote !== ""
                width: syncTab.width
                text: forks.scheduleNote
                color: forks.scheduleFailed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Column {
                id: updatesSection
                visible: forks.updates !== null
                width: syncTab.width
                spacing: Style.space(6)

                SettingRow {
                  owner: root
                  width: updatesSection.width
                  title: "Update my copies"
                  subtitle: "Installed plugins and clean clones update after a merge"
                  checked: !!forks.updates && forks.updates.enabled === true
                  onFlipped: forks.setUpdates(!(forks.updates && forks.updates.enabled))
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
              }
            }

            Column {
              id: agentSection
              visible: view.section === "agent" && view.rolesReady
              width: parent.width
              spacing: Style.space(6)

              Text {
                textFormat: Text.PlainText
                visible: Model.noAgent(forks.agent)
                width: agentSection.width
                text: "No agent installed, so conflicts wait for you"
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Harness {
                service: forks
                owner: root
                width: agentSection.width
              }

              Tuning {
                service: forks
                owner: root
                width: agentSection.width
              }

              Row {
                spacing: Style.space(8)

                Button {
                  text: "Edit instructions"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: forks.instructions("edit")
                }

                Button {
                  visible: forks.agent !== null && forks.agent.instructions === "user"
                  text: "Reset"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: { root.resetReview = false; root.resetConfirmOpen = true }
                }
              }

              SettingRow {
                owner: root
                width: agentSection.width
                title: "Fork conventions"
                subtitle: Model.conventionsText(forks.skills)
                checked: forks.conventions
                onFlipped: forks.setConventions(!forks.conventions)
              }

              Text {
                textFormat: Text.PlainText
                visible: text !== ""
                width: agentSection.width
                text: forks.agentSaving ? "" : forks.agentNote
                color: forks.agentFailed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            Column {
              id: reviewTab
              visible: view.section === "review" && view.rolesReady
              width: parent.width
              spacing: Style.space(6)

              SettingRow {
                owner: root
                width: reviewTab.width
                title: "Review the agent's merge"
                subtitle: "A second agent checks each merge until it's clean"
                checked: forks.review === null || forks.review.enabled !== false
                onFlipped: forks.setReview(!(forks.review === null || forks.review.enabled !== false))
              }

              Column {
                id: reviewSection
                visible: forks.review !== null && forks.review.enabled !== false
                width: reviewTab.width
                spacing: Style.space(6)

                Harness {
                  service: forks
                  owner: root
                  forReview: true
                  width: reviewSection.width
                }

                Tuning {
                  service: forks
                  owner: root
                  forReview: true
                  width: reviewSection.width
                }

                Row {
                  spacing: Style.space(8)

                  Button {
                    text: "Edit instructions"
                    bordered: true
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: forks.instructions("edit", true)
                  }

                  Button {
                    visible: forks.review !== null && forks.review.instructions === "user"
                    text: "Reset"
                    bordered: true
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: { root.resetReview = true; root.resetConfirmOpen = true }
                  }
                }
              }

              Text {
                textFormat: Text.PlainText
                visible: text !== ""
                width: reviewTab.width
                text: forks.agentSaving ? "" : forks.agentNote
                color: forks.agentFailed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            Column {
              id: machineSection
              visible: view.section === "machines"
              width: parent.width
              spacing: Style.space(6)

              Dropdown {
                id: runnerList
                width: machineSection.width
                label: "Runs on"
                fontFamily: root.fontFamily
                enabled: forks.choosing === ""
                value: forks.runner
                options: Model.machineRows(forks.machines, forks.runner).map(function(machine) {
                  return { value: machine.target,
                           label: machine.name + (machine.self ? " (this machine)" : "") + (machine.online ? "" : " · offline") }
                })
                onChanged: function(value) {
                  if (value !== forks.runner) forks.chooseRunner(value)
                  runnerList.value = Qt.binding(function() { return forks.runner })
                }
              }

              RowLayout {
                width: machineSection.width
                spacing: Style.space(8)

                TextField {
                  id: hostField
                  Layout.fillWidth: true
                  placeholderText: "Other ssh host"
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

              Column {
                id: othersSection
                visible: forks.status === "ok" && forks.enabledCount > 0 && forks.updates !== null
                width: machineSection.width
                spacing: Style.space(6)

                RowLayout {
                  width: othersSection.width
                  spacing: Style.space(8)

                  PanelSectionHeader {
                    Layout.fillWidth: true
                    text: "Other machines"
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                  }

                  Button {
                    text: root.addingMachine ? "Done" : "Add"
                    bordered: true
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    Layout.alignment: Qt.AlignVCenter
                    onClicked: {
                      root.addingMachine = !root.addingMachine
                      if (root.addingMachine)
                        forks.loadPeers()
                    }
                  }
                }

                Text {
                  textFormat: Text.PlainText
                  visible: root.addingMachine
                  width: othersSection.width
                  text: "Kept updated over ssh after each merge. Needs python3 and git."
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }

                Flow {
                  visible: root.addingMachine
                  width: othersSection.width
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
                      onClicked: forks.changeMachine("add", modelData.target)
                    }
                  }
                }

                RowLayout {
                  visible: root.addingMachine
                  width: othersSection.width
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
                    onClicked: forks.changeMachine("add", otherHostField.text.trim())
                  }
                }

                Repeater {
                  model: Model.otherMachineRows(forks.updates, Date.now())

                  ColumnLayout {
                    id: otherRow
                    required property var modelData
                    width: othersSection.width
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
                  width: othersSection.width
                  text: forks.otherNote
                  color: forks.otherFailed ? root.urgent : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }
              }
            }

            Column {
              id: upkeepSettings
              visible: view.section === "upkeep"
              width: parent.width
              spacing: Style.space(10)

              Text {
                textFormat: Text.PlainText
                visible: !forks.upkeepSettingsReady
                width: upkeepSettings.width
                text: forks.upkeepError !== "" ? forks.upkeepError : "Reading your repos…"
                color: forks.upkeepError !== "" ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Column {
                visible: forks.upkeepSettingsReady
                width: upkeepSettings.width
                spacing: Style.space(10)

                PanelSectionHeader {
                  width: upkeepSettings.width
                  text: "Schedule"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Flow {
                  width: upkeepSettings.width
                  spacing: Style.space(6)

                  Repeater {
                    model: Model.WEEKDAYS

                    Button {
                      required property string modelData
                      text: Model.weekdayLabel(modelData).slice(0, 3)
                      selected: forks.upkeepSchedule.weekdays.indexOf(modelData) >= 0
                      bordered: true
                      foreground: root.foreground
                      fontFamily: root.fontFamily
                      fontSize: Style.font.caption
                      focusable: false
                      onClicked: forks.setUpkeepWeekdays(Model.toggledWeekdays(forks.upkeepSchedule.weekdays, modelData))
                    }
                  }
                }

                Dropdown {
                  id: upkeepHour
                  width: upkeepSettings.width
                  label: "Hour on the runner"
                  fontFamily: root.fontFamily
                  value: String(forks.upkeepSchedule.hour)
                  options: Model.hourOptions()
                  onChanged: function(value) {
                    if (value !== String(forks.upkeepSchedule.hour)) forks.setUpkeepHour(value)
                    upkeepHour.value = Qt.binding(function() { return String(forks.upkeepSchedule.hour) })
                  }
                }

                Text {
                  textFormat: Text.PlainText
                  visible: forks.upkeepScheduleNote !== ""
                  width: upkeepSettings.width
                  text: forks.upkeepScheduleNote
                  color: forks.upkeepScheduleFailed ? root.urgent : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }

                PanelSectionHeader {
                  width: upkeepSettings.width
                  text: "Agent"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                }

                Harness {
                  service: forks
                  owner: root
                  forUpkeep: true
                  width: upkeepSettings.width
                }

                Tuning {
                  service: forks
                  owner: root
                  forUpkeep: true
                  width: upkeepSettings.width
                }

                Text {
                  textFormat: Text.PlainText
                  visible: text !== ""
                  width: upkeepSettings.width
                  text: forks.upkeepAgentSaveText("") === "" ? forks.upkeepAgentNote : ""
                  color: forks.upkeepAgentFailed ? root.urgent : root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }
              }
            }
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

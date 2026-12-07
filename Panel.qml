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

  function cancelDiscard() {
    discardConfirm.opened = false
    unsaved.cancelDiscard()
  }

  onOpenedChanged: {
    if (!opened) { cancelDiscard(); unsaved.closeDetails(); return }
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
  UnsavedService {
    id: unsaved
    onDiscardPreviewChanged: if (discardPreview) frontFlick.contentY = 0
    onAskErrorChanged: if (askError && view.onUnsaved) frontFlick.contentY = 0
    onDetailFileChanged: if (view.onUnsavedItem) backFlick.contentY = 0
  }
  Translations { id: unsavedStrings; directory: Qt.resolvedUrl("i18n") }

  // A fork's row, with its strip under it; the Forks tab's rows, those on and those folded away alike.
  Component {
    id: forkRowComponent

    ColumnLayout {
      id: forkRow
      required property string modelData
      readonly property var fork: Model.forkOf(root.listed, modelData)
      readonly property bool expanded: fork.enabled && root.expandedSlug === modelData
      readonly property string pendingReview: forks.reviewActionFor(modelData)
      readonly property string needs: Model.needsText(fork)  // what the fork needs the user for, its row's own line
      readonly property var logs: Model.needsLogs(fork)  // what the needs line's Log and Check log open
      readonly property bool agentShown: !Model.agentNeeded(fork)  // else the needs line says the agent stopped
      width: front.width
      spacing: Style.space(2)
      opacity: (Model.switchable(fork) ? 1 : 0.5) * (forks.unreachable ? 0.5 : 1)

      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(8)

        // A click on the fork's name turns the card to its page; one on the chevron of a switched-on fork opens its
        // strip, and closes it.
        RowLayout {
          Layout.fillWidth: true
          spacing: Style.space(8)

          ColumnLayout {
            Layout.fillWidth: true
            spacing: Style.space(1)

            TapHandler { onTapped: view.showRepo(forkRow.modelData, false) }
            HoverHandler { cursorShape: Qt.PointingHandCursor }

            Text {
              textFormat: Text.PlainText
              Layout.fillWidth: true
              text: Model.shortName(forkRow.fork.slug)
              color: forkRow.fork.enabled ? root.foreground : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              elide: Text.ElideRight
            }

            RowLayout {
              Layout.fillWidth: true
              visible: forkLine.text !== ""
              spacing: Style.space(8)

              Text {
                id: forkLine
                textFormat: Text.PlainText
                Layout.fillWidth: true
                text: forkRow.needs || (forkRow.pendingReview === "" ? Model.statusText(forkRow.fork)
                  : forks.reviewActionLabel(forkRow.pendingReview, forkRow.modelData))
                color: forkRow.needs !== "" ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }

              RowActions {
                visible: forkRow.needs !== ""
                log: forkRow.logs.log
                checkLog: forkRow.logs.checkLog
                prUrl: forkRow.fork.pr ? Model.safeUrl(forkRow.fork.pr.url) : ""
                reviewSlug: Model.stoppedReview(forkRow.fork) ? forkRow.modelData : ""
              }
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

            TapHandler {
              onTapped: {
                forks.forkNote = ""
                root.expandedSlug = forkRow.expanded ? "" : forkRow.modelData
              }
            }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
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
        visible: agentLine.text !== "" || Model.reviewFindings(forkRow.fork) !== ""
        Layout.fillWidth: true
        spacing: Style.space(8)

        Text {
          id: agentLine
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: forkRow.agentShown ? Model.agentText(forkRow.fork) : ""
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }

        Button {
          visible: forkRow.logs.log !== "" && forkRow.needs === ""  // else Log is on the row's line
          text: "Open log"
          foreground: root.foreground
          fontFamily: root.fontFamily
          fontSize: Style.font.caption
          onClicked: forks.openLog(forkRow.logs.log)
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
        visible: Model.checkText(forkRow.fork) !== "" && !Model.checkNeeded(forkRow.fork)  // else the needs line says it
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
      readonly property bool needsYou: Model.upkeepNeedsYou(repo)
      readonly property string prUrl: !!run && !!run.pr ? Model.upkeepUrl(repo) : ""
      readonly property string logText: !!run ? String(run.log || "") : ""  // shown whatever its characters
      readonly property string logPath: Model.plainPath(logText)  // opened in an editor only when plain
      width: front.width
      spacing: Style.space(2)
      opacity: forks.unreachable ? 0.5 : 1

      RowLayout {
        Layout.fillWidth: true
        spacing: Style.space(8)

        // The name opens the changelog; the chevron opens the controls.
        RowLayout {
          Layout.fillWidth: true
          spacing: Style.space(8)

          ColumnLayout {
            Layout.fillWidth: true
            spacing: Style.space(1)

            TapHandler { onTapped: view.showRepo(upkeepRow.modelData, true) }
            HoverHandler { cursorShape: Qt.PointingHandCursor }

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
                elide: Model.upkeepActive(upkeepRow.repo) && !upkeepRow.needsYou ? Text.ElideMiddle : Text.ElideRight  // a long folder, not the phase
              }

              RowActions {
                log: upkeepRow.needsYou ? upkeepRow.logPath : ""
                prUrl: upkeepRow.prUrl
                reviewSlug: Model.upkeepStopped(upkeepRow.repo) ? upkeepRow.modelData : ""
                forUpkeep: true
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

            TapHandler { onTapped: root.expandedSlug = upkeepRow.expanded ? "" : upkeepRow.modelData }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
          }
        }

        ToggleSwitch {
          checked: upkeepRow.repo.enabled
          foreground: root.foreground
          Layout.alignment: Qt.AlignVCenter
          onToggled: forks.setUpkeep(upkeepRow.repo.slug, !upkeepRow.repo.enabled)
        }
      }

      // The repo's strip: how its PRs are finished, a run now and its log.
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
              visible: upkeepRow.logPath !== "" && !upkeepRow.needsYou  // else Log is on the row's line
              text: "Open log"
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: forks.openLog(upkeepRow.logPath)
            }
          }
        }
      }
    }
  }

  property bool resetConfirmOpen: false
  property bool resetReview: false  // the reset asked for is of the reviewer's instructions
  property bool resetUpkeep: false  // the reset asked for is of upkeep's instructions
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

  // A role's harness: a preset found on the runner, the agent's own (for the reviewer), or a custom command, which
  // shows its field once picked. `forUpkeep` makes it upkeep's role, saved through `upkeep agent|review`.
  component Harness: ColumnLayout {
    id: harness
    // Inline components don't see the panel's ids: it and its service are handed in.
    property var service: null
    property var owner: null
    property bool forReview: false
    property bool forUpkeep: false
    property UnsavedService selection: null
    property string autoLabel: ""
    property bool customPicked: false
    onForUpkeepChanged: customPicked = false
    readonly property var agent: !service ? null : forUpkeep ? service.upkeepAgent : service.agent
    readonly property var review: !service ? null : forUpkeep ? service.upkeepReview : service.review
    readonly property var choices: selection ? selection.choices
      : !service ? [] : forReview ? Model.reviewChoices(review, agent) : Model.agentChoices(agent)
    readonly property string current: {
      if (selection) return selection.preset
      for (var i = 0; i < choices.length; i++)
        if (choices[i].current) return choices[i].custom ? "custom" : choices[i].id
      return ""
    }
    readonly property string customText: forReview ? Model.reviewCustom(review) : Model.customCommand(agent)
    spacing: Style.space(4)

    Dropdown {
      id: harnessList
      Layout.fillWidth: true
      fontFamily: harness.owner.fontFamily
      value: harness.customPicked ? "custom" : harness.current
      options: (harness.selection ? [{ value: "", label: harness.autoLabel }] : []).concat(
        harness.choices.map(function(choice) {
          return { value: choice.custom ? "custom" : choice.id, label: choice.title }
        }))
      onChanged: function(value) {
        harness.customPicked = !harness.selection && value === "custom"
        if (harness.selection) harness.selection.pickPreset(value)
        else if (value !== "custom" && value !== harness.current) {
          if (harness.forReview) harness.service.setReviewer(value, harness.forUpkeep)
          else harness.service.setAgent(value, harness.forUpkeep)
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
        if (harness.forReview) harness.service.setCustomReviewer(text, harness.forUpkeep)
        else harness.service.setCustomAgent(text, harness.forUpkeep)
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
    property bool forUpkeep: false  // upkeep's role, saved through `upkeep agent|review`
    property UnsavedService selection: null
    readonly property var role: selection ? selection.role : !tuning.service ? null : forUpkeep
      ? Model.tuningOf(tuning.service.upkeepAgent, tuning.service.upkeepReview, forReview)
      : Model.tuningOf(tuning.service.agent, tuning.service.review, forReview)
    readonly property var held: selection ? selection.held
      : role && role.preset !== "" ? tuning.service.listings[role.preset] : undefined
    readonly property var listing: typeof held === "object" && held !== null ? held : null
    readonly property string model: role ? role.model : ""
    readonly property string effort: role ? role.effort : ""
    readonly property var levels: Model.effortLevels(listing, model)
    visible: role !== null
    spacing: Style.space(6)

    function pick(flag, value, current) {
      if (value === (current || Model.DEFAULT)) return
      if (selection) selection.pickTuning(flag, value)
      else tuning.service.setTuning(forReview, flag, value, forUpkeep)
    }

    function fieldLabel(label, flag) {
      var saving = tuning.service ? tuning.service.agentSaveText(tuning.forReview, flag, tuning.forUpkeep) : ""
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

  // A row's actions at the end of its line, as small as the line: its run's log, its PR check's, its PR, a stopped
  // review's retry and dismissal. Each shows only with what it acts on.
  component RowActions: RowLayout {
    id: actions
    property string log: ""
    property string checkLog: ""  // the sync PR's failed local check's, when Log is a stopped agent's
    property string prUrl: ""
    property string reviewSlug: ""  // a repo whose loop stopped
    property bool forUpkeep: false
    spacing: Style.space(8)

    Button {
      visible: actions.log !== ""
      text: "Log"
      foreground: root.foreground
      fontFamily: root.fontFamily
      fontSize: Style.font.caption
      onClicked: forks.openLog(actions.log)
    }

    Button {
      visible: actions.checkLog !== ""
      text: "Check log"
      foreground: root.foreground
      fontFamily: root.fontFamily
      fontSize: Style.font.caption
      onClicked: forks.openLog(actions.checkLog)
    }

    Button {
      visible: actions.prUrl !== ""
      text: "Open PR"
      foreground: root.foreground
      fontFamily: root.fontFamily
      fontSize: Style.font.caption
      onClicked: root.browse(actions.prUrl)
    }

    Repeater {
      model: actions.reviewSlug !== "" ? ["retry", "dismiss"] : []

      Button {
        required property string modelData
        text: forks.reviewActionLabel(modelData, actions.reviewSlug, actions.forUpkeep)
        enabled: forks.canManageReview(actions.reviewSlug, actions.forUpkeep)
        foreground: root.foreground
        fontFamily: root.fontFamily
        fontSize: Style.font.caption
        onClicked: forks.actOnReview(modelData, actions.reviewSlug, actions.forUpkeep)
      }
    }
  }

  // The front lists forks, upkeep repos or unsaved work. The back holds maintenance settings, machines and changelogs.
  QtObject {
    id: view
    property bool flipped: false
    onFlippedChanged: if (!flipped && onUnsavedItem) unsaved.closeDetails()
    readonly property bool onUnsavedItem: unsaved.detailItem !== null
    property string front: "forks"
    readonly property bool onUnsaved: view.front === "unsaved"
    onOnUnsavedChanged: if (!onUnsaved) root.cancelDiscard()
    property bool offOpen: false  // the fold of the rows that are off
    property string tab: "forks"  // the tab of the settings: "forks" | "upkeep" | "unsaved"
    property bool machines: false
    readonly property bool forUpkeep: view.tab === "upkeep"
    property string repoSlug: ""  // the repo whose page the back shows, "" for none
    property bool pageForUpkeep: false
    readonly property bool onRepo: repoSlug !== ""
    readonly property bool onSettings: !machines && !onRepo && !onUnsavedItem
    readonly property bool forkSettings: onSettings && tab === "forks"
    readonly property bool upkeepSettings: onSettings && forUpkeep
    readonly property bool unsavedSettings: onSettings && tab === "unsaved"
    readonly property bool rolesReady: (forkSettings || upkeepSettings) && forks.choosing === "" && (forUpkeep ? forks.upkeepSettingsReady
      : forks.status === "ok" && forks.enabledCount > 0 && forks.agent !== null)
    readonly property string roleNote: forUpkeep ? (forks.upkeepAgentSaving ? "" : forks.upkeepAgentNote)
      : (forks.agentSaving ? "" : forks.agentNote)
    readonly property bool roleFailed: forUpkeep ? forks.upkeepAgentFailed : forks.agentFailed
    readonly property bool noteForReview: forUpkeep ? forks.upkeepAgentNoteForReview : forks.agentNoteForReview
    readonly property var agent: forUpkeep ? forks.upkeepAgent : forks.agent
    readonly property var reviewer: forUpkeep ? forks.upkeepReview : forks.review

    function show() {
      machines = false
      repoSlug = ""
      backFlick.contentY = 0
      flipped = true
      showTab(view.front)
    }

    // A tab of the settings; Upkeep's reads its repos and lists its roles' models when first shown.
    function showTab(which) {
      tab = which
      if (which !== "upkeep") return
      forks.showUpkeep()
      forks.showUpkeepSettings()
    }

    // The agent's or the reviewer's line under its controls: its save in flight, else the last one's answer.
    function roleLine(forReview) {
      var saving = forks.agentSaveText(forReview, "", forUpkeep)
      if (saving !== "") return { text: saving, failed: false }
      return { text: noteForReview === forReview ? roleNote : "", failed: roleFailed }
    }

    function showMachines() {
      machines = true
      repoSlug = ""
      backFlick.contentY = 0
      flipped = true
    }

    function showRepo(slug, upkeep) {
      machines = false
      pageForUpkeep = upkeep
      repoSlug = slug
      backFlick.contentY = 0
      flipped = true
    }

    function showUnsavedItem(machine, item) {
      root.cancelDiscard()
      machines = false
      repoSlug = ""
      backFlick.contentY = 0
      unsaved.openDetails(machine, item)
      flipped = true
    }

    function showFront(which) {
      if (which !== view.front) {
        offOpen = false
        frontFlick.contentY = 0
      }
      view.front = which
      root.expandedSlug = ""
      if (which === "upkeep") forks.showUpkeep()
      if (onUnsaved && !unsaved.requested) unsaved.refresh()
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
  readonly property var onSlugs: view.onUnsaved ? [] : view.front === "forks" ? forkOnSlugs : repoOnSlugs
  readonly property var offSlugs: view.onUnsaved ? [] : view.front === "forks" ? forkOffSlugs : repoOffSlugs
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
      blocked: discardConfirm.opened
      onCloseRequested: {
        if (discardConfirm.opened || unsaved.discardPreview) root.cancelDiscard()
        else if (root.resetConfirmOpen) root.resetConfirmOpen = false
        else if (root.findingsText !== "") root.findingsText = ""
        else if (view.flipped) view.flipped = false
        else if (view.onUnsaved && unsavedWork.expandedRow) unsavedWork.expandedRow = null
        else if (root.expandedSlug !== "") root.expandedSlug = ""
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onMoveRequested: function(dx, dy) {
        if (view.flipped || !view.onUnsaved || dy === 0) return
        if (frontFlick.scrollOpenRow(unsavedWork.expandedRow, dy)) return
        const button = unsavedWork.focusDisclosure(dy)
        if (button) frontFlick.reveal(button)
      }
      onTextKey: function(text) {
        if (text !== "r" && text !== "R") return
        if (!view.flipped && view.onUnsaved) unsaved.refresh()
        else forks.refresh(true)
      }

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

          function reveal(item) {
            if (height <= 0) return
            const top = item.mapToItem(contentItem, 0, 0).y
            const bottom = top + item.height
            if (item.height > height || top < contentY) contentY = top
            else if (bottom > contentY + height) contentY = bottom - height
          }

          // Keep the same keyboard target while reading details taller than the viewport.
          function scrollOpenRow(row, step) {
            if (!row || !row.disclosure.focus || row.height <= height || height <= 0) return false
            const top = row.mapToItem(contentItem, 0, 0).y
            const limit = step > 0 ? top + row.height - height : top
            const remaining = step * (limit - contentY)
            if (remaining <= 0) return false
            contentY += step * Math.min(remaining, height / 2)
            return true
          }

          Column {
            id: front
            width: frontFlick.width
            spacing: Style.space(10)

            PanelHero {
              width: parent.width
              title: "Omaintain"
              meta: view.onUnsaved ? unsavedWork.summary : view.front === "upkeep"
                ? Model.upkeepSummary(root.upkeepState, forks.upkeepRepos) : Model.summary(forks.status, forks.forks)
              foreground: root.foreground
              fontFamily: root.fontFamily
              iconComponent: Component {
                Text {
                  textFormat: Text.PlainText
                  text: root.forkGlyph
                  color: !view.onUnsaved && forks.badgeCount > 0 ? root.urgent : root.foreground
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

            // The scanner runs independently of the maintenance runner.
            Button {
              text: view.onUnsaved ? unsavedStrings.t("unsaved.refresh")
                : Model.runnerText(forks.runnerName, forks.unreachable, forks.unreachableSince, !forks.remote)
              tooltipText: view.onUnsaved ? unsavedStrings.t("unsaved.refresh") : ""
              enabled: !view.onUnsaved || unsaved.canRefresh
              foreground: !view.onUnsaved && forks.unreachable ? root.urgent : root.dim
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              horizontalPadding: 0
              leftAlign: true
              onClicked: view.onUnsaved ? unsaved.refresh() : view.showMachines()
            }

            Row {
              spacing: Style.space(8)

              Repeater {
                model: [{ id: "forks", title: "Forks" }, { id: "upkeep", title: "Upkeep" },
                  { id: "unsaved", title: unsavedStrings.t("unsaved.tab") }]

                Button {
                  required property var modelData
                  text: modelData.title
                  bordered: view.front === modelData.id
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: view.showFront(modelData.id)
                }
              }
            }

            UnsavedWork {
              id: unsavedWork
              visible: view.onUnsaved
              width: parent.width
              scan: unsaved
              strings: unsavedStrings
              onConfirmDiscardRequested: discardConfirm.opened = true
              onItemRequested: function(machine, item) { view.showUnsavedItem(machine, item) }
              onRowRevealRequested: function(row) {
                if (view.onUnsaved && !view.flipped) frontFlick.reveal(row)
              }
              foreground: root.foreground
              dim: root.dim
              urgent: root.urgent
              fontFamily: root.fontFamily
            }

            // The engine's words are shown as they come, never as rich text.
            Text {
              textFormat: Text.PlainText
              visible: text !== ""
              width: parent.width
              text: view.onUnsaved ? "" : forks.error || (forks.settingFailed ? forks.settingNote : "")
                || (view.front === "upkeep" && forks.upkeepFailed ? forks.upkeepNote : "")
                || (view.front === "upkeep" && forks.upkeepRepos.length > 0 ? forks.upkeepError : "")
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              wrapMode: Text.WordWrap
            }

            ReviewFeedback {
              width: parent.width
              visible: !view.onUnsaved && text !== ""
            }

            Text {
              textFormat: Text.PlainText
              visible: !view.onUnsaved && forks.status !== "ok" && forks.message !== ""
              width: parent.width
              text: forks.message
              color: forks.status === "error" ? root.urgent : root.foreground
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
              wrapMode: Text.WordWrap
            }

            Button {
              visible: !view.onUnsaved && forks.status === "logged-out"
              text: "Sign in to GitHub"
              bordered: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              onClicked: forks.signIn()
            }

            // The rows that are on, then the fold of those that are off, closed until it is clicked. Both tabs share them.
            Repeater {
              model: root.onSlugs
              delegate: view.front === "forks" ? forkRowComponent : upkeepRowComponent
            }

            OffFold {
              visible: root.offSlugs.length > 0
              width: front.width
              label: "Off " + root.offSlugs.length
              opened: view.offOpen
              foreground: root.dim
              fontFamily: root.fontFamily
              onToggled: view.offOpen = !view.offOpen
            }

            Repeater {
              model: view.offOpen ? root.offSlugs : []
              delegate: view.front === "forks" ? forkRowComponent : upkeepRowComponent
            }

            Text {
              textFormat: Text.PlainText
              visible: !view.onUnsaved && (view.front === "forks" ? (forks.forks.length === 0 || forks.status !== "ok")
                : forks.upkeepRepos.length === 0)
              width: parent.width
              text: view.front === "forks" ? Model.emptyText(forks.status, forks.loading)
                : forks.upkeepError || (forks.upkeep === null ? "Reading your repos…"
                  : root.upkeepState === "ok" ? "There are no repos on GitHub you can push to yet." : forks.upkeep.message)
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
              title: view.onUnsavedItem ? unsaved.detailItem.repo || unsavedStrings.t("unsaved.tab")
                : view.onRepo ? Model.shortName(view.repoSlug) : view.machines ? "Machines" : "Settings"
              meta: view.onUnsavedItem ? unsaved.detailMachine.name : ""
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
                  tooltipText: view.onUnsaved ? unsavedStrings.t("unsaved.back")
                    : view.front === "upkeep" ? "Back to the repos" : "Back to the forks"
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: view.flipped = false
                }
              }
            }

            ButtonGroup {
              visible: view.onSettings
              options: [{ value: "forks", label: "Forks" }, { value: "upkeep", label: "Upkeep" },
                { value: "unsaved", label: unsavedStrings.t("unsaved.tab") }]
              value: view.tab
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              focusable: false
              onChanged: function(value) { view.showTab(value) }
            }

            PanelSeparator {
              width: parent.width
              foreground: root.foreground
            }

            Text {
              textFormat: Text.PlainText
              readonly property bool failed: view.forUpkeep ? !forks.upkeepSettingsReady && forks.upkeepError !== ""
                : forks.choosing === "" && (forks.unreachable || (!view.rolesReady && forks.error !== ""))
              visible: (view.forkSettings || view.upkeepSettings) && text !== ""
              width: parent.width
              text: {
                if (view.forUpkeep) return forks.upkeepSettingsReady ? "" : forks.upkeepError || "Reading your repos…"
                if (failed) return forks.unreachable ? "Can't reach " + forks.runnerName + "." : forks.error
                return Model.settingsPlaceholder(forks.choosing, forks.runnerName, forks.status, forks.loading,
                  forks.enabledCount, view.rolesReady, forks.message)
              }
              color: failed ? root.urgent : root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            ColumnLayout {
              id: askSettings
              visible: view.unsavedSettings
              width: parent.width
              spacing: Style.space(6)
              readonly property bool active: view.flipped && visible
              onActiveChanged: if (active) unsaved.loadPreference()

              PanelSectionHeader {
                text: unsavedStrings.t("unsaved.ask")
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              Text {
                Layout.fillWidth: true
                text: unsavedStrings.t("unsaved.askSettingsHint")
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }

              Harness {
                Layout.fillWidth: true
                owner: root
                selection: unsaved
                autoLabel: unsavedStrings.t("unsaved.autoHarness")
                enabled: !unsaved.asking && unsaved.choices.length > 0
              }

              Tuning {
                Layout.fillWidth: true
                owner: root
                selection: unsaved
                enabled: !unsaved.asking
              }

              Text {
                Layout.fillWidth: true
                visible: unsaved.preferenceError !== ""
                text: unsaved.preferenceError
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                color: root.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
              }
            }

            UnsavedDetails {
              visible: view.onUnsavedItem
              width: parent.width
              scan: unsaved
              strings: unsavedStrings
              foreground: root.foreground
              dim: root.dim
              urgent: root.urgent
              fontFamily: root.fontFamily
            }

            // What the repo's last sync or upkeep PR changed.
            Column {
              id: repoPage
              readonly property var changelog: Model.forkOf(view.pageForUpkeep ? forks.upkeepRepos : root.listed, view.repoSlug).changelog || null
              visible: view.onRepo
              width: parent.width
              spacing: Style.space(6)

              Text {
                textFormat: Text.PlainText
                visible: text !== ""
                width: parent.width
                text: Model.changelogMeta(repoPage.changelog, Date.now())
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Repeater {
                model: Model.changelogLines(repoPage.changelog, view.pageForUpkeep)

                Text {
                  required property string modelData
                  textFormat: Text.PlainText
                  width: repoPage.width
                  text: (repoPage.changelog ? "• " : "") + modelData
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  wrapMode: Text.WordWrap
                }
              }

              Button {
                visible: !!repoPage.changelog && Model.safeUrl(repoPage.changelog.url) !== ""
                text: repoPage.changelog ? (view.pageForUpkeep ? "Upkeep PR #" : "Sync PR #") + repoPage.changelog.pr : ""
                foreground: root.foreground
                fontFamily: root.fontFamily
                fontSize: Style.font.caption
                onClicked: root.browse(repoPage.changelog.url)
              }
            }

            // What the forks get is for all of them, so it can be chosen before the first is switched on.
            Column {
              id: switchesSide
              visible: view.forkSettings && forks.status === "ok" && forks.settings !== null
              width: parent.width
              spacing: Style.space(10)

              PanelSectionHeader { text: "Schedule"; foreground: root.foreground; fontFamily: root.fontFamily }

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
              id: syncSide
              visible: view.forkSettings && forks.status === "ok" && forks.enabledCount > 0
              width: parent.width
              spacing: Style.space(10)

              Dropdown {
                id: syncEvery
                width: syncSide.width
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
                width: syncSide.width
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
                width: syncSide.width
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
                width: syncSide.width
                text: forks.scheduleNote
                color: forks.scheduleFailed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              Column {
                id: updatesSection
                visible: forks.updates !== null
                width: syncSide.width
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
              id: upkeepSchedule
              visible: view.upkeepSettings && forks.upkeepSettingsReady
              width: parent.width
              spacing: Style.space(10)

              PanelSectionHeader { text: "Schedule"; foreground: root.foreground; fontFamily: root.fontFamily }

              Flow {
                width: upkeepSchedule.width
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
                width: upkeepSchedule.width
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
                width: upkeepSchedule.width
                text: forks.upkeepScheduleNote
                color: forks.upkeepScheduleFailed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            Column {
              id: agentSection
              visible: view.rolesReady
              width: parent.width
              spacing: Style.space(6)

              PanelSectionHeader {
                text: "Agent"
                topPadding: Style.space(8)  // apart from the section above
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              Text {
                textFormat: Text.PlainText
                visible: !view.forUpkeep && Model.noAgent(forks.agent)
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
                forUpkeep: view.forUpkeep
                width: agentSection.width
              }

              Tuning {
                service: forks
                owner: root
                forUpkeep: view.forUpkeep
                width: agentSection.width
              }

              Row {
                spacing: Style.space(8)

                Button {
                  text: "Edit instructions"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: forks.instructions("edit", false, view.forUpkeep)
                }

                Button {
                  visible: view.agent !== null && view.agent.instructions === "user"
                  text: "Reset"
                  bordered: true
                  foreground: root.foreground
                  fontFamily: root.fontFamily
                  onClicked: { root.resetReview = false; root.resetUpkeep = view.forUpkeep; root.resetConfirmOpen = true }
                }
              }

              Text {
                textFormat: Text.PlainText
                readonly property var line: view.roleLine(false)
                visible: text !== ""
                width: agentSection.width
                text: line.text
                color: line.failed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }

              SettingRow {
                visible: !view.forUpkeep
                owner: root
                width: agentSection.width
                title: "Fork conventions"
                subtitle: Model.conventionsText(forks.skills)
                checked: forks.conventions
                onFlipped: forks.setConventions(!forks.conventions)
              }
            }

            Column {
              id: reviewerSide
              visible: view.rolesReady && view.reviewer !== null
              width: parent.width
              spacing: Style.space(6)

              PanelSectionHeader {
                text: "Reviewer"
                topPadding: Style.space(8)  // apart from the section above
                foreground: root.foreground
                fontFamily: root.fontFamily
              }

              SettingRow {
                visible: !view.forUpkeep
                owner: root
                width: reviewerSide.width
                title: "Review the agent's merge"
                subtitle: "A second agent checks each merge until it's clean"
                checked: forks.review === null || forks.review.enabled !== false
                onFlipped: forks.setReview(!(forks.review === null || forks.review.enabled !== false))
              }

              Column {
                id: reviewSection
                visible: view.reviewer !== null && view.reviewer.enabled !== false
                width: reviewerSide.width
                spacing: Style.space(6)

                Harness {
                  service: forks
                  owner: root
                  forReview: true
                  forUpkeep: view.forUpkeep
                  width: reviewSection.width
                }

                Tuning {
                  service: forks
                  owner: root
                  forReview: true
                  forUpkeep: view.forUpkeep
                  width: reviewSection.width
                }

                Row {
                  spacing: Style.space(8)

                  Button {
                    text: "Edit instructions"
                    bordered: true
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: forks.instructions("edit", true, view.forUpkeep)
                  }

                  Button {
                    visible: view.reviewer !== null && view.reviewer.instructions === "user"
                    text: "Reset"
                    bordered: true
                    foreground: root.foreground
                    fontFamily: root.fontFamily
                    onClicked: { root.resetReview = true; root.resetUpkeep = view.forUpkeep; root.resetConfirmOpen = true }
                  }
                }
              }

              Text {
                textFormat: Text.PlainText
                readonly property var line: view.roleLine(true)
                visible: text !== ""
                width: reviewerSide.width
                text: line.text
                color: line.failed ? root.urgent : root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            Column {
              id: machineSection
              visible: view.machines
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
          forks.instructions("reset", root.resetReview, root.resetUpkeep)
        }
      }

      ConfirmDialog {
        id: discardConfirm
        anchors.fill: parent
        z: 10
        message: unsavedStrings.t("unsaved.confirmDiscard")
        confirmText: unsavedStrings.t("unsaved.discardBranch")
        foreground: root.foreground
        fontFamily: root.fontFamily
        onOpenedChanged: {
          if (opened) {
            selectedIndex = 0
            forceActiveFocus()
          } else keyCatcher.forceActiveFocus()
        }
        Keys.onPressed: function(event) {
          if (!event.isAutoRepeat) handleKey(event)
          event.accepted = true
        }
        onCanceled: root.cancelDiscard()
        onConfirmed: {
          opened = false
          unsaved.confirmDiscard()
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

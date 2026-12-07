pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Ui

Column {
  id: root
  required property UnsavedService scan
  required property Translations strings
  required property color foreground
  required property color dim
  required property color urgent
  required property string fontFamily
  signal discardScrollRequested(int step)
  signal rowRevealRequested(Item row)
  signal itemRequested(var machine, var item)

  readonly property int total: scan.report ? scan.report.total : 0
  readonly property string summary: scan.loading ? strings.t("unsaved.scanning")
    : scan.report ? strings.tn("unsaved.count", total).arg(I18n.formatNumber(total)) : ""
  spacing: Style.space(10)
  property Item expandedRow: null
  property bool offlineOpen: false
  readonly property var machines: scan.report ? scan.report.machines.filter(machine => machine.items.length > 0
    || ((machine.status !== "ok" || scan.failed) && (machine.local || !!machine.seen_at))) : []
  readonly property var offline: machines.filter(machine => machine.status === "offline")
  onVisibleChanged: if (!visible) { expandedRow = null; offlineOpen = false }

  function focusDisclosure(step) {
    const buttons = []
    for (const group of [machineRows, offlineRows]) {
      for (let i = 0; i < group.count; i++) {
        const rows = group.itemAt(i).rows
        for (let j = 0; j < rows.count; j++) buttons.push(rows.itemAt(j).disclosure)
      }
    }
    if (buttons.length === 0) return null
    const current = buttons.findIndex(button => button.focus)
    const next = current < 0 ? (step > 0 ? 0 : buttons.length - 1) : current + step
    if (next < 0 || next >= buttons.length) return null
    const button = buttons[next]
    button.forceActiveFocus(Qt.TabFocusReason)
    return button
  }

  function itemSummary(item) {
    if (item.kind === "worktree") return strings.t("unsaved.staleWorktree")
    const files = item.kind === "uncommitted"
    if (!item.count) return strings.t(files ? "unsaved.uncommitted" : "unsaved.unpushed")
    return strings.tn(files ? "unsaved.files" : "unsaved.commits", item.count).arg(I18n.formatNumber(item.count))
  }

  function machineStatus(machine) {
    const states = {offline: "unsaved.offline", failed: "unsaved.scanFailed", unknown: "unsaved.unknown",
      unsupported: "unsaved.unsupported"}
    const state = states[machine.status] ? strings.t(states[machine.status]) : ""
    if (!machine.seen_at || (machine.status === "ok" && !scan.failed)) return state
    const date = new Date(machine.seen_at)
    const when = isNaN(date.getTime()) ? machine.seen_at : date.toLocaleString(Qt.locale(I18n.formatLocale), Locale.ShortFormat)
    return state ? strings.t("unsaved.statusAndLastGood").arg(state).arg(when)
      : strings.t("unsaved.lastGood").arg(when)
  }

  component WorkText: Text {
    width: parent.width
    textFormat: Text.PlainText
    color: root.foreground
    font.family: root.fontFamily
    font.pixelSize: Style.font.body
    wrapMode: Text.Wrap
  }

  WorkText {
    visible: root.scan.failed
    text: root.strings.t("unsaved.refreshFailed")
    color: root.urgent
  }

  WorkText {
    visible: root.scan.askError !== ""
    text: root.scan.askError
    color: root.urgent
    font.pixelSize: Style.font.bodySmall
  }

  WorkText {
    visible: root.scan.discardAction !== ""
    text: root.strings.t(root.scan.discardAction === "confirm" ? "unsaved.discarding" : "unsaved.previewingDiscard")
    color: root.dim
  }

  WorkText {
    visible: root.scan.discardError !== ""
    text: root.scan.discardError
    color: root.urgent
  }

  // Keep the exact plan and its actions together in the panel's scroll area.
  Column {
    id: preview
    readonly property var target: root.scan.discardPreview
    property bool confirmSelected: false
    visible: target !== null
    width: root.width
    spacing: Style.space(3)
    onVisibleChanged: if (visible) {
      confirmSelected = false
      forceActiveFocus()
    }

    function handleDiscardKey(event) {
      if (!visible) return
      event.accepted = true
      if (event.key === Qt.Key_Up || event.key === Qt.Key_Down) {
        root.discardScrollRequested(event.key === Qt.Key_Up ? -1 : 1)
      } else if (!event.isAutoRepeat) {
        if (event.key === Qt.Key_Escape) root.scan.cancelDiscard()
        else if ([Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Left, Qt.Key_Right].includes(event.key)) {
          confirmSelected = !confirmSelected
          root.rowRevealRequested(actions)
        } else if ([Qt.Key_Enter, Qt.Key_Return, Qt.Key_Space].includes(event.key)) {
          if (confirmSelected) root.scan.confirmDiscard()
          else root.scan.cancelDiscard()
        }
      }
    }
    Keys.onPressed: event => handleDiscardKey(event)

    WorkText { text: root.strings.t("unsaved.discardPreview"); font.bold: true }
    WorkText { text: preview.target ? root.strings.t("unsaved.discardMachine").arg(preview.target.machine) : "" }
    WorkText { text: preview.target ? root.strings.t("unsaved.discardRepo").arg(preview.target.repo) : "" }
    WorkText { text: preview.target ? root.strings.t("unsaved.discardRef").arg(preview.target.ref) : "" }
    WorkText { text: preview.target ? root.strings.t("unsaved.discardCommit").arg(preview.target.oid) : "" }
    WorkText {
      text: preview.target?.switch_to ? root.strings.t("unsaved.discardSwitch").arg(preview.target.switch_to)
        : root.strings.t("unsaved.discardNoSwitch")
    }
    WorkText { text: root.strings.t("unsaved.discardUndo"); color: root.dim }

    Row {
      id: actions
      spacing: Style.space(8)
      Button {
        text: root.strings.t("unsaved.cancel")
        foreground: root.foreground
        fontFamily: root.fontFamily
        selected: !preview.confirmSelected
        onClicked: root.scan.cancelDiscard()
      }
      Button {
        text: root.strings.t("unsaved.discardBranch")
        foreground: root.urgent
        accent: root.urgent
        fontFamily: root.fontFamily
        bordered: true
        selected: preview.confirmSelected
        onClicked: root.scan.confirmDiscard()
      }
    }
  }

  Column {
    readonly property var recovery: root.scan.discardRecovery
    visible: recovery !== null
    width: root.width
    spacing: Style.space(3)

    WorkText { text: parent.recovery ? root.strings.t("unsaved.recoveryExpiry").arg(parent.recovery.expires_at) : "" }
    WorkText { text: parent.recovery ? root.strings.t("unsaved.restoreBranch").arg(parent.recovery.machine).arg(parent.recovery.repo) : "" }
    TextEdit {
      width: parent.width
      text: parent.recovery ? parent.recovery.restore : ""
      textFormat: TextEdit.PlainText
      readOnly: true
      selectByMouse: true
      wrapMode: TextEdit.Wrap
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }
  }

  WorkText {
    visible: !!root.scan.report && !root.scan.loading && root.machines.length === 0
    text: root.strings.t("unsaved.empty")
    color: root.dim
  }

  component SummaryText: Text {
    textFormat: Text.PlainText
    font.family: root.fontFamily
    maximumLineCount: 1
    elide: Text.ElideRight
  }

  Repeater {
    id: machineRows
    model: root.machines.filter(machine => machine.status !== "offline")
    delegate: machineSection
  }

  OffFold {
    width: parent.width
    visible: root.offline.length > 0
    label: root.strings.t("unsaved.offlineFold").arg(I18n.formatNumber(root.offline.length))
    opened: root.offlineOpen
    foreground: root.dim
    fontFamily: root.fontFamily
    onToggled: root.offlineOpen = !root.offlineOpen
  }

  Repeater {
    id: offlineRows
    model: root.offlineOpen ? root.offline : []
    delegate: machineSection
  }

  Component {
    id: machineSection

    Column {
      id: machine
      required property var modelData
      property alias rows: workRows
      width: root.width
      spacing: Style.space(10)

      Column {
        width: machine.width
        spacing: Style.space(1)

        WorkText {
          text: machine.modelData.name
          font.bold: true
        }

        WorkText {
          visible: text !== ""
          text: root.machineStatus(machine.modelData)
          color: root.dim
          font.pixelSize: Style.font.caption
        }
      }

      Repeater {
        id: workRows
        model: machine.modelData.items

        ColumnLayout {
          id: work
          required property var modelData
          readonly property bool expanded: root.expandedRow === work
          property alias disclosure: detailsButton
          width: machine.width
          spacing: 0

          // The Loader and wrapped text resize the row after the chevron is pressed.
          onHeightChanged: if (expanded || disclosure.focus) Qt.callLater(revealAfterLayout)
          function revealAfterLayout() {
            if (expanded || disclosure.focus) root.rowRevealRequested(work)
          }

          RowLayout {
            Layout.fillWidth: true
            spacing: Style.space(8)

            Item {
              id: brief
              Layout.fillWidth: true
              implicitHeight: Math.max(repoLabel.implicitHeight, kindLabel.implicitHeight)
              activeFocusOnTab: true
              Accessible.role: Accessible.Button
              Accessible.name: work.modelData.repo || root.itemSummary(work.modelData)
              Accessible.onPressAction: root.itemRequested(machine.modelData, work.modelData)
              Keys.onReturnPressed: root.itemRequested(machine.modelData, work.modelData)
              Keys.onSpacePressed: root.itemRequested(machine.modelData, work.modelData)
              TapHandler { onTapped: root.itemRequested(machine.modelData, work.modelData) }
              HoverHandler { cursorShape: Qt.PointingHandCursor }

              SummaryText {
                id: repoLabel
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, Math.max(0, brief.width - kindLabel.width - Style.space(6)))
                text: work.modelData.repo || ""
                color: root.foreground
                font.pixelSize: Style.font.body
              }

              SummaryText {
                id: kindLabel
                anchors.verticalCenter: parent.verticalCenter
                x: repoLabel.width > 0 ? repoLabel.width + Style.space(6) : 0
                width: Math.min(implicitWidth, brief.width)
                text: root.itemSummary(work.modelData)
                color: root.dim
                font.pixelSize: Style.font.caption
              }
            }

            Button {
              id: detailsButton
              iconText: work.expanded ? "󰅃" : "󰅀"
              tooltipText: root.strings.t(work.expanded ? "unsaved.hideDetails" : "unsaved.showDetails")
              foreground: root.dim
              fontFamily: root.fontFamily
              iconSize: Style.font.body
              horizontalPadding: Style.space(2)
              focusable: true
              Accessible.role: Accessible.Button
              Accessible.name: work.modelData.repo ? tooltipText + ": " + work.modelData.repo : tooltipText
              Accessible.onPressAction: clicked()
              onClicked: root.expandedRow = work.expanded ? null : work
            }

            Button {
              visible: machine.modelData.status === "ok" && !!work.modelData.path
                && work.modelData.kind === "unpushed" && !!work.modelData.branch
              enabled: root.scan.canAsk(machine.modelData, work.modelData)
              text: root.strings.t("unsaved.discard")
              focusable: true
              foreground: root.urgent
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.scan.previewDiscard(machine.modelData, work.modelData)
            }
            Button {
              visible: machine.modelData.status === "ok" && !!work.modelData.path
              enabled: root.scan.canAsk(machine.modelData, work.modelData)
              text: root.strings.t("unsaved.ask")
              focusable: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.scan.launchAsk(machine.modelData, work.modelData)
            }
          }

          Loader {
            active: work.expanded
            visible: active
            Layout.fillWidth: true
            Layout.topMargin: Style.space(4)
            Layout.bottomMargin: Style.space(4)

            sourceComponent: Column {
              spacing: Style.space(3)

              WorkText {
                visible: text !== ""
                text: work.modelData.text || ""
              }

              TextEdit {
                width: parent.width
                visible: text !== ""
                text: work.modelData.path || ""
                textFormat: TextEdit.PlainText
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.Wrap
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
              }
            }
          }
        }
      }
    }
  }
}

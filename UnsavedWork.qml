pragma ComponentBehavior: Bound
import QtQuick
import qs.Commons
import qs.Ui

Column {
  id: root
  required property UnsavedService scan
  required property Component askPicker
  required property Translations strings
  required property color foreground
  required property color dim
  required property color urgent
  required property string fontFamily
  signal confirmDiscardRequested()

  readonly property int total: scan.report ? scan.report.total : 0
  readonly property string summary: scan.loading ? strings.t("unsaved.scanning")
    : scan.report ? strings.tn("unsaved.count", total).arg(I18n.formatNumber(total)) : ""
  spacing: Style.space(12)

  function machineStatus(machine) {
    const states = {offline: "unsaved.offline", failed: "unsaved.scanFailed", unknown: "unsaved.unknown"}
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
    visible: root.scan.discardAction !== ""
    text: root.strings.t(root.scan.discardAction === "confirm" ? "unsaved.discarding" : "unsaved.previewingDiscard")
    color: root.dim
  }

  WorkText {
    visible: root.scan.discardError !== ""
    text: root.scan.discardError
    color: root.urgent
  }

  Column {
    readonly property var target: root.scan.discardPreview
    visible: target !== null
    width: root.width
    spacing: Style.space(3)

    WorkText { text: root.strings.t("unsaved.discardPreview") }
    WorkText { text: parent.target ? root.strings.t("unsaved.discardMachine").arg(parent.target.machine) : "" }
    WorkText { text: parent.target ? root.strings.t("unsaved.discardRepo").arg(parent.target.repo) : "" }
    WorkText { text: parent.target ? root.strings.t("unsaved.discardRef").arg(parent.target.ref) : "" }
    WorkText { text: parent.target ? root.strings.t("unsaved.discardCommit").arg(parent.target.oid) : "" }

    Row {
      spacing: Style.space(8)
      Button {
        text: root.strings.t("unsaved.cancelAsk")
        foreground: root.foreground
        fontFamily: root.fontFamily
        focusable: true
        onClicked: root.scan.cancelDiscard()
      }
      Button {
        text: root.strings.t("unsaved.reviewDiscard")
        foreground: root.urgent
        fontFamily: root.fontFamily
        focusable: true
        onClicked: root.confirmDiscardRequested()
      }
    }
  }

  Column {
    readonly property var recovery: root.scan.discardRecovery
    visible: recovery !== null
    width: root.width
    spacing: Style.space(3)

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

  Repeater {
    model: root.scan.report ? root.scan.report.machines : []

    Column {
      id: machine
      required property var modelData
      width: root.width
      spacing: Style.space(3)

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

      WorkText {
        visible: machine.modelData.status === "ok" && !root.scan.failed && machine.modelData.items.length === 0
        text: root.strings.t("unsaved.clean")
        color: root.dim
      }

      Repeater {
        model: machine.modelData.items

        Column {
          id: work
          required property var modelData
          width: machine.width
          spacing: Style.space(2)

          WorkText {
            leftPadding: Style.space(10)
            visible: text !== ""
            text: work.modelData.repo || ""
          }

          WorkText {
            leftPadding: Style.space(10)
            text: work.modelData.text
            color: root.dim
            font.pixelSize: Style.font.bodySmall
          }

          WorkText {
            leftPadding: Style.space(10)
            visible: text !== ""
            text: work.modelData.path || ""
            color: root.dim
            font.pixelSize: Style.font.caption
          }

          Row {
            x: Style.space(10)
            visible: !picker.active && machine.modelData.status === "ok" && !!work.modelData.path
            spacing: Style.space(8)

            Button {
              enabled: root.scan.canAsk(machine.modelData, work.modelData)
              text: root.strings.t("unsaved.ask")
              focusable: true
              foreground: root.foreground
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.scan.openAsk(work, machine.modelData, work.modelData)
            }
            Button {
              visible: work.modelData.kind === "unpushed" && !!work.modelData.branch
              enabled: root.scan.canAsk(machine.modelData, work.modelData)
              text: root.strings.t("unsaved.discard")
              focusable: true
              foreground: root.urgent
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              onClicked: root.scan.previewDiscard(machine.modelData, work.modelData)
            }
          }

          Loader {
            id: picker
            x: Style.space(10)
            width: work.width - x
            active: root.scan.askRow === work
            sourceComponent: root.askPicker
          }
        }
      }
    }
  }
}

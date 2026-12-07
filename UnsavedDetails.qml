pragma ComponentBehavior: Bound
import QtQuick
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
  spacing: Style.space(6)

  readonly property bool lightBackground: {
    const bg = Color.background
    return bg ? 0.213 * bg.r + 0.715 * bg.g + 0.072 * bg.b > 0.5 : false
  }
  readonly property string addedColor: lightBackground ? "#176b38" : "#8ad68a"
  readonly property string removedColor: lightBackground ? "#a12424" : "#ff9090"

  function colorPatch(patch) {
    let inHunk = false
    return '<pre style="white-space: pre-wrap; margin: 0">' + patch.split("\n").map(line => {
      if (line.startsWith("diff --git ")) inHunk = false
      if (line.startsWith("@@ ")) inHunk = true
      const escaped = line.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      const color = inHunk && (line[0] === "+" ? addedColor : line[0] === "-" ? removedColor : "")
      return color ? '<span style="color: ' + color + '">' + escaped + '</span>' : escaped
    }).join("\n") + '</pre>'
  }

  component DetailText: Text {
    width: parent.width
    textFormat: Text.PlainText
    wrapMode: Text.Wrap
    color: root.dim
    font.family: root.fontFamily
    font.pixelSize: Style.font.caption
  }

  DetailText { text: root.scan.detailItem ? root.scan.detailItem.text : "" }
  DetailText { text: root.scan.detailItem ? root.scan.detailItem.path : "" }
  DetailText {
    visible: !root.scan.detailLive
    text: root.strings.t("unsaved.detailsOffline")
  }
  DetailText {
    visible: root.scan.detailLoading
    text: root.strings.t("unsaved.detailsLoading")
  }
  DetailText {
    visible: root.scan.detailError !== ""
    text: root.scan.detailError
    color: root.urgent
  }

  Column {
    width: parent.width
    spacing: Style.space(4)
    visible: root.scan.detailFile === "" && root.scan.detailReport !== null

    PanelSectionHeader {
      text: root.strings.t("unsaved.changedFiles")
      foreground: root.foreground
      fontFamily: root.fontFamily
    }
    DetailText {
      visible: !!root.scan.detailReport?.base
      text: root.scan.detailReport?.base ? root.strings.t("unsaved.comparedWith").arg(root.scan.detailReport.base.slice(0, 12)) : ""
    }
    DetailText {
      visible: root.scan.detailReport?.files?.length === 0
      text: root.strings.t("unsaved.noChangedFiles")
    }
    Repeater {
      model: root.scan.detailReport?.files || []

      Button {
        required property var modelData
        width: parent.width
        leftAlign: true
        text: modelData.status + "  " + modelData.path
        foreground: root.foreground
        fontFamily: root.fontFamily
        fontSize: Style.font.caption
        onClicked: root.scan.requestDetails(modelData.path)
      }
    }
    DetailText {
      visible: !!root.scan.detailReport?.truncated
      text: root.strings.t("unsaved.filesTruncated")
    }
  }

  Column {
    width: parent.width
    spacing: Style.space(4)
    visible: root.scan.detailFile !== ""

    Button {
      text: root.strings.t("unsaved.backToFiles")
      foreground: root.foreground
      fontFamily: root.fontFamily
      onClicked: root.scan.showFileList()
    }
    DetailText { text: root.scan.detailFile; color: root.foreground }
    DetailText {
      visible: root.scan.detailDiff?.diffs?.length === 0
      text: root.strings.t(root.scan.detailDiff?.untracked ? "unsaved.untrackedNoDiff" : "unsaved.noDiff")
    }
    Repeater {
      model: root.scan.detailDiff?.diffs || []

      Column {
        required property var modelData
        width: parent.width
        spacing: Style.space(4)

        PanelSectionHeader {
          text: root.strings.t("unsaved.diff." + parent.modelData.kind)
          foreground: root.foreground
          fontFamily: root.fontFamily
        }
        TextEdit {
          width: parent.width
          text: root.colorPatch(parent.modelData.text)
          textFormat: TextEdit.RichText
          readOnly: true
          selectByMouse: true
          wrapMode: TextEdit.Wrap
          color: root.foreground
          font.family: "monospace"
          font.pixelSize: Style.font.caption
        }
      }
    }
    DetailText {
      visible: !!root.scan.detailDiff?.truncated
      text: root.strings.t("unsaved.diffTruncated")
    }
  }
}

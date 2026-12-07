import QtQuick
import QtQuick.Layouts
import qs.Commons

Item {
  id: root
  required property string label
  required property bool opened
  required property color foreground
  required property string fontFamily
  signal toggled()

  implicitHeight: row.implicitHeight
  activeFocusOnTab: true
  Accessible.role: Accessible.Button
  Accessible.name: label
  Accessible.onPressAction: toggled()
  Keys.onReturnPressed: toggled()
  Keys.onSpacePressed: toggled()

  RowLayout {
    id: row
    width: parent.width
    spacing: Style.space(8)

    Text {
      Layout.fillWidth: true
      text: root.label
      textFormat: Text.PlainText
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
    }

    Text {
      text: root.opened ? "󰅃" : "󰅀"
      textFormat: Text.PlainText
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
    }
  }

  TapHandler { onTapped: root.toggled() }
  HoverHandler { cursorShape: Qt.PointingHandCursor }
}

// TvNotice above full-screen apps and video, through layer-shell (the way Plasma Bigscreen shows its own
// overlays). Needs org.kde.layershell (package layer-shell-qt6-imports); without it TvNotice.qml is used.
import QtQuick
import org.kde.layershell as LayerShell

TvNotice {
    LayerShell.Window.scope: "chameleon-updater-notice"
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorRight
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
}

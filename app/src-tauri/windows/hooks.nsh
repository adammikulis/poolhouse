; The Windows installer's steps beyond copying files (tauri.windows.conf.json, bundle.windows.nsis.installerHooks).
;
; The daemon and the node's supervisor are poolhouse-headless.exe processes that hold that file, so an install over an older
; copy and an uninstall stop them before anything is written or removed: the node is asked to stop, then every process of that
; image is ended. By image and not by tree (no /T): an update is a setup the daemon started, and it has to outlive the daemon.
;
; The firewall is not touched: Poolhouse raises no administrator prompt, and the daemon says the line to run.

!macro PoolhouseStop
  ${If} ${FileExists} "$INSTDIR\poolhouse-headless.exe"
    nsExec::Exec '"$INSTDIR\poolhouse-headless.exe" -m poolhouse.node_launch stop'
    Pop $0
  ${EndIf}
  nsExec::Exec '"$SYSDIR\taskkill.exe" /F /IM poolhouse-headless.exe'
  Pop $0
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro PoolhouseStop
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro PoolhouseStop
!macroend

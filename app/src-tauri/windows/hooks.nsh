; The Windows installer's steps beyond copying files (tauri.windows.conf.json, bundle.windows.nsis.installerHooks).
;
; The daemon and the node's supervisor are poolhouse-headless.exe processes that hold that file, so an install over an older
; copy and an uninstall stop them before anything is written or removed: the node is asked to stop, then every process running
; from this folder's poolhouse-headless.exe is ended, and no other copy's. Only that file and not the process tree: an update
; is a setup the daemon started, and it has to outlive the daemon.
;
; The firewall is not touched: Poolhouse raises no administrator prompt, and the daemon says the line to run.

!macro PoolhouseStop
  ${If} ${FileExists} "$INSTDIR\poolhouse-headless.exe"
    nsExec::Exec '"$INSTDIR\poolhouse-headless.exe" -m poolhouse.node_launch stop'
    Pop $0
    ; handed over in the environment, so no character of the folder's name is read as script
    System::Call 'Kernel32::SetEnvironmentVariable(t "POOLHOUSE_SETUP_STOPS", t "$INSTDIR\poolhouse-headless.exe")'
    nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "Get-CimInstance Win32_Process | Where-Object ExecutablePath -eq $$env:POOLHOUSE_SETUP_STOPS | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -PassThru } | Wait-Process -Timeout 30"`
    Pop $0
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro PoolhouseStop
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro PoolhouseStop
!macroend

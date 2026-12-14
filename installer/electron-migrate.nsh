; OKEworkplace Electron 安装包迁移与卸载提示
;
; 背景：2.5.3 及更早版本是 Inno Setup 的 pywebview 壳，卸载项在
; HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\{6F3A...}_is1。
; 新版沿用同一 AppId 的展示习惯，但由 electron-builder 生成新的卸载项。
; 本脚本负责：
; 1) 删除旧 Inno 卸载项、旧开始菜单目录与旧桌面快捷方式，避免控制面板出现两个 OKEworkplace；
; 2) 记录旧安装目录，把 .first_run_done 复制到新安装根目录，升级后不重复弹授权引导；
; 3) 保留旧安装目录里的程序与数据，作为回滚路径，等新版本验证通过后再人工清理；
; 4) 卸载时询问是否删除运行数据，默认保留；静默卸载一律保留。

!include "LogicLib.nsh"

!define OKE_LEGACY_UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\{6F3A2C1E-9B74-4E0B-9C3D-5A1E7F2B8D64}_is1"
!define OKE_STATE_KEY "Software\OKEworkplace"

!macro customInit
  ; 同目录升级时安装器可能先清理旧文件；先把首次引导标记备份到临时目录。
  ${If} ${FileExists} "$INSTDIR\.first_run_done"
    CopyFiles /SILENT "$INSTDIR\.first_run_done" "$TEMP\OKE_first_run_done"
  ${EndIf}

  ReadRegStr $R0 HKCU "${OKE_LEGACY_UNINST_KEY}" "InstallLocation"
  ${If} $R0 != ""
    WriteRegStr HKCU "${OKE_STATE_KEY}" "LegacyInstallDir" "$R0"
    ; 旧 pywebview 壳可能仍在运行并占用 8000 端口；安装前按进程名结束。
    nsExec::ExecToLog 'taskkill /F /T /IM OKEworkplace_v*.exe'
  ${EndIf}

  ; 删除旧 Inno 卸载项：保留 Old InstallLocation 到 OKE_STATE_KEY 供卸载清理使用。
  DeleteRegKey HKCU "${OKE_LEGACY_UNINST_KEY}"
  DeleteRegKey HKLM "${OKE_LEGACY_UNINST_KEY}"
  ; 旧 Inno 开始菜单放在 OKEworkplace 子目录；新快捷方式直接放在“程序”根下。
  RMDir /r "$SMPROGRAMS\OKEworkplace"
  ; 旧桌面快捷方式指向旧 exe，先删除；新快捷方式会按安装选项重新创建。
  Delete "$DESKTOP\OKEworkplace.lnk"
!macroend

!macro customInstall
  ; 恢复同目录升级备份的首次引导标记。
  ${If} ${FileExists} "$TEMP\OKE_first_run_done"
    CopyFiles /SILENT "$TEMP\OKE_first_run_done" "$INSTDIR\.first_run_done"
    Delete "$TEMP\OKE_first_run_done"
  ${EndIf}

  ; 升级场景：旧安装目录与新安装目录不同（例如旧版装在 D:\哈迪斯\OKEworkplace），
  ; 把安装级首次引导标记复制到新根目录，避免重复弹授权。
  ReadRegStr $R0 HKCU "${OKE_STATE_KEY}" "LegacyInstallDir"
  ${If} $R0 != ""
  ${AndIf} $R0 != "$INSTDIR"
    ${If} ${FileExists} "$R0\.first_run_done"
      CopyFiles /SILENT "$R0\.first_run_done" "$INSTDIR\.first_run_done"
    ${EndIf}
  ${EndIf}
  ; 不删除旧安装目录里的 exe / _internal / data：保留回滚路径。
  ; 旧卸载项已删除，旧卸载器不会再出现在控制面板里，也不会误删新程序。
!macroend

!macro customUnInstall
  ; 静默卸载保持数据，便于脚本化升级/排障时不误删。
  ${IfNot} ${Silent}
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 \
      "是否同时删除本机运行数据与授权凭证？$\r$\n$\r$\n默认保留，重新安装后可直接继续使用（推荐）。" \
      IDNO oke_keep_data

    RMDir /r "$LOCALAPPDATA\OKEworkplace"

    ; 旧 Inno 版本可能把 data 放在程序目录；一并清理，但只删 data 子目录。
    ReadRegStr $R0 HKCU "${OKE_STATE_KEY}" "LegacyInstallDir"
    ${If} $R0 != ""
      ${If} ${FileExists} "$R0\data\*.*"
        RMDir /r "$R0\data"
      ${EndIf}
    ${EndIf}

    oke_keep_data:
  ${EndIf}

  DeleteRegKey HKCU "${OKE_STATE_KEY}"
!macroend

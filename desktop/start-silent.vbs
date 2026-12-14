' OKEworkplace Electron 开发/测试静默启动（无控制台）
' 用法：双击本文件，或在 PowerShell 执行 wscript desktop\start-silent.vbs
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = appDir
electron = appDir & "\node_modules\electron\dist\electron.exe"
If Not fso.FileExists(electron) Then
  MsgBox "未找到 Electron，请先在 desktop 目录执行 npm install。", 16, "OKEworkplace"
  WScript.Quit 1
End If
shell.Run """" & electron & """ .", 0, False

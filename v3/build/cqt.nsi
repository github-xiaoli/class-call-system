; 班级叫号器 v3 安装包（NSIS 3）
; 壳只负责界面/快捷方式/卸载项；程序文件由 make_installer.py 追加到 exe 末尾的 payload.7z 提供。

Unicode true
!include MUI2.nsh

!include "build_defs.nsh"

Name "${APP_NAME}"
OutFile "${OUTFILE}"
InstallDir "$PROGRAMFILES64\\${APP_NAME}"
InstallDirRegKey HKLM "Software\\${APP_NAME}" "InstallDir"
ShowInstDetails show
ShowUninstDetails show

; 正式包要管理员（写 Program Files）；测试包装到用户目录，不提权
!ifdef TESTMODE
  RequestExecutionLevel user
  InstallDir "$LOCALAPPDATA\\${APP_NAME}"
!else
  RequestExecutionLevel admin
!endif

VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "CompanyName" "${APP_PUBLISHER}"
VIAddVersionKey "LegalCopyright" "GPLv3"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES

; 完成页：勾上就立即启动
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!define MUI_FINISHPAGE_RUN_TEXT "立即启动班级叫号器"
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Var AutostartCheck

; ------------------------------------------------------------------ 安装
Section "主程序" SecMain
  SetOutPath "$INSTDIR"

  ; 先停掉正在运行的实例，免得覆盖文件失败
  Call StopApp

  DetailPrint "正在解压程序文件（约 200MB，请稍候）…"
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "${SEVENZR}"
  SetOutPath "$INSTDIR"
  nsExec::ExecToLog '"$PLUGINSDIR\7zr.exe" x "$EXEPATH" -o"$INSTDIR" -y'
  Pop $0
  StrCmp $0 "0" 0 extract_failed

  ; 校验关键文件，缺一个就当作失败，别留半截安装
  IfFileExists "$INSTDIR\\version.json" 0 missing
  IfFileExists "$INSTDIR\\python\\pythonw.exe" 0 missing
  IfFileExists "$INSTDIR\\start.py" 0 missing
  Goto verified

  missing:
    MessageBox MB_ICONSTOP "解压不完整（缺少关键文件），安装中止。"
    Abort
  extract_failed:
    MessageBox MB_ICONSTOP "解压失败（7zr 返回 $0），安装中止。"
    Abort

  verified:
  ; 放行局域网访问（手机/平板直连这台电脑的网页服务）
  DetailPrint "正在添加防火墙规则（局域网访问）…"
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="班级叫号器-局域网访问"'
  Pop $0
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="班级叫号器-局域网访问" dir=in action=allow protocol=TCP localport=8848 profile=any description="班级叫号器网页服务"'
  Pop $0

  ; 数据目录要给普通用户写权限（存名单、OTA 更新、日志都写这里）
  nsExec::ExecToLog 'icacls "$INSTDIR" /grant *S-1-5-32-545:(OI)(CI)M /T /C'
  Pop $0

  ; 快捷方式
  CreateDirectory "$SMPROGRAMS\\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\\${APP_NAME}\\${APP_NAME}.lnk" "$INSTDIR\\python\\pythonw.exe" "start.py" "$INSTDIR" 0 SW_SHOWMINIMIZED "" "班级叫号器"
  CreateShortCut "$SMPROGRAMS\\${APP_NAME}\\卸载.lnk" "$INSTDIR\\uninstall.exe"
  CreateShortCut "$DESKTOP\\${APP_NAME}.lnk" "$INSTDIR\\python\\pythonw.exe" "start.py" "$INSTDIR" 0 SW_SHOWMINIMIZED "" "班级叫号器"

  ; 卸载项
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "Publisher" "${APP_PUBLISHER}"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "DisplayIcon" "$INSTDIR\\data\\icon.ico"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "UninstallString" '"$INSTDIR\\uninstall.exe"'
  WriteRegStr HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "QuietUninstallString" '"$INSTDIR\\uninstall.exe" /S'
  WriteRegDWORD HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "NoModify" 1
  WriteRegDWORD HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}" "NoRepair" 1
  WriteRegStr HKLM "Software\\${APP_NAME}" "InstallDir" "$INSTDIR"

  WriteUninstaller "$INSTDIR\\uninstall.exe"
SectionEnd

; 开机自启（默认勾选）：往「启动」文件夹放快捷方式，和设置页面里的开关是同一个东西
Section "开机自动启动" SecAuto
  CreateShortCut "$SMSTARTUP\\${APP_NAME}.lnk" "$INSTDIR\\python\\pythonw.exe" "start.py" "$INSTDIR" 0 SW_SHOWMINIMIZED "" "班级叫号器"
SectionEnd

Function LaunchApp
  Exec '"$INSTDIR\\python\\pythonw.exe" start.py'
FunctionEnd

Function StopApp
  nsExec::ExecToLog 'taskkill /IM pythonw.exe /F'
  Pop $0
  Sleep 800
FunctionEnd

; ------------------------------------------------------------------ 卸载
Section "Uninstall"
  Call un.StopApp

  Delete "$SMSTARTUP\\${APP_NAME}.lnk"
  Delete "$DESKTOP\\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\\${APP_NAME}\\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\\${APP_NAME}\\卸载.lnk"
  RMDir "$SMPROGRAMS\\${APP_NAME}"

  DeleteRegKey HKLM "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${APP_NAME}"
  DeleteRegKey HKLM "Software\\${APP_NAME}"

  ; 清掉安装时加的防火墙规则
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="班级叫号器-局域网访问"'
  Pop $0

  ; 数据留不留，问一句；静默卸载默认保留
  IfSilent keep_data
  MessageBox MB_YESNO|MB_ICONQUESTION "要连名单和叫号记录一起删掉吗？$\n（选「否」会保留 data 目录）" IDYES drop_data IDNO keep_data
  drop_data:
    RMDir /r "$INSTDIR\\data"
  keep_data:

  ; 删程序文件但保留 data
  RMDir /r "$INSTDIR\\python"
  Delete "$INSTDIR\\*.py"
  Delete "$INSTDIR\\*.bat"
  Delete "$INSTDIR\\*.vbs"
  Delete "$INSTDIR\\*.json"
  Delete "$INSTDIR\\uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd

Function un.StopApp
  nsExec::ExecToLog 'taskkill /IM pythonw.exe /F'
  Pop $0
  Sleep 800
FunctionEnd

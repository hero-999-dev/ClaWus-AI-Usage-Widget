; ClaWus setup. Build:
;   makensis /INPUTCHARSET UTF8 /DVERSION=3.6.0 /DSOURCE=<folder with ClaWus.exe and _internal> /DOUT=<setup.exe> ClaWus.nsi
; For the current user only, so no administrator rights. An update keeps settings.json.
Unicode true
!include MUI2.nsh
!include FileFunc.nsh
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\ClaWus"

Name "ClaWus"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\ClaWus"
InstallDirRegKey HKCU "${KEY}" InstallLocation      ; an update goes where ClaWus already is
RequestExecutionLevel user
AllowSkipFiles off
SetCompressor /SOLID lzma
VIProductVersion "${VERSION}.0"
VIAddVersionKey ProductName "ClaWus"
VIAddVersionKey FileDescription "ClaWus Setup"
VIAddVersionKey FileVersion "${VERSION}"
VIAddVersionKey ProductVersion "${VERSION}"
VIAddVersionKey LegalCopyright "MIT License"

!define MUI_ICON "..\logo.ico"
!define MUI_UNICON "..\logo.ico"
!define MUI_FINISHPAGE_RUN "$INSTDIR\ClaWus.exe"
!define MUI_FINISHPAGE_SHOWREADME ""
!define MUI_FINISHPAGE_SHOWREADME_TEXT "$(Desktop)"
!define MUI_FINISHPAGE_SHOWREADME_NOTCHECKED
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION DesktopShortcut
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipOnUpdate
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE CheckFolder
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "Turkish"
LangString Locked ${LANG_ENGLISH} "ClaWus could not be closed. Quit it from the tray and run this again."
LangString Locked ${LANG_TURKISH} "ClaWus kapatılamadı. Simgesinden Quit ile kapatıp yeniden deneyin."

LangString Desktop ${LANG_ENGLISH} "Create a desktop shortcut"
LangString Desktop ${LANG_TURKISH} "Masaüstüne kısayol koy"
LangString NoWrite ${LANG_ENGLISH} "ClaWus cannot write to this folder. Please choose another one."
LangString NoWrite ${LANG_TURKISH} "ClaWus bu klasöre yazamıyor. Lütfen başka bir klasör seçin."
LangString Taken ${LANG_ENGLISH} "Another program is in this folder. Please choose another one."
LangString Taken ${LANG_TURKISH} "Bu klasörde başka bir program var. Lütfen başka bir klasör seçin."
LangString Keep ${LANG_ENGLISH} "Keep your token history? The file clawus-tokens.db then stays in this folder:$\r$\n$INSTDIR"
LangString Keep ${LANG_TURKISH} "Token geçmişiniz kalsın mı? O zaman clawus-tokens.db dosyası bu klasörde kalır:$\r$\n$INSTDIR"

Function SkipOnUpdate
  ReadRegStr $0 HKCU "${KEY}" InstallLocation
  ${If} $0 != ""
  ${AndIf} ${FileExists} "$0\ClaWus.exe"
    Abort
  ${EndIf}
FunctionEnd

; ClaWus keeps its settings beside the program, so it must be able to write there.
Function CheckFolder
  ${If} ${FileExists} "$INSTDIR\_internal\*.*"
  ${AndIfNot} ${FileExists} "$INSTDIR\ClaWus.exe"
    MessageBox MB_OK|MB_ICONEXCLAMATION "$(Taken)"
    Abort
  ${EndIf}
  ClearErrors
  CreateDirectory "$INSTDIR"
  FileOpen $0 "$INSTDIR\clawus-write-test.tmp" w
  ${If} ${Errors}
    MessageBox MB_OK|MB_ICONEXCLAMATION "$(NoWrite)"
    Abort
  ${EndIf}
  FileClose $0
  Delete "$INSTDIR\clawus-write-test.tmp"
FunctionEnd

Function DesktopShortcut
  SetOutPath "$INSTDIR"
  CreateShortcut "$DESKTOP\ClaWus.lnk" "$INSTDIR\ClaWus.exe"
  WriteRegDWORD HKCU "${KEY}" DesktopShortcut 1
FunctionEnd

; ClaWus updates itself with /S /RESTART: start it again afterwards, also when the update failed.
!macro RESTART_APP
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/RESTART" $1
  ${IfNot} ${Errors}
  ${AndIf} ${FileExists} "$INSTDIR\ClaWus.exe"
    SetOutPath "$INSTDIR"
    Exec '"$INSTDIR\ClaWus.exe"'
  ${EndIf}
!macroend

Function .onInstSuccess
  !insertmacro RESTART_APP
FunctionEnd

Function .onInstFailed
  !insertmacro RESTART_APP
FunctionEnd

; Closes ClaWus and waits until its program file can be replaced.
!macro CLOSE_APP
  nsExec::Exec '"$SYSDIR\taskkill.exe" /F /IM ClaWus.exe'
  Pop $0
  StrCpy $1 0
  ${Do}
    ClearErrors
    Delete "$INSTDIR\ClaWus.exe"
    ${IfNot} ${Errors}
      ${Break}
    ${EndIf}
    IntOp $1 $1 + 1
    ${If} $1 > 20
      MessageBox MB_OK|MB_ICONSTOP "$(Locked)" /SD IDOK
      SetErrorLevel 2
      Abort
    ${EndIf}
    Sleep 300
  ${Loop}
!macroend

Section
  !insertmacro CLOSE_APP
  RMDir /r "$INSTDIR\_internal"
  SetOutPath "$INSTDIR"
  File "${SOURCE}\ClaWus.exe"
  File /r "${SOURCE}\_internal"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\ClaWus.lnk" "$INSTDIR\ClaWus.exe"
  WriteRegStr HKCU "${KEY}" DisplayName "ClaWus"
  WriteRegStr HKCU "${KEY}" DisplayVersion "${VERSION}"
  WriteRegStr HKCU "${KEY}" Publisher "hero-999-dev"
  WriteRegStr HKCU "${KEY}" DisplayIcon "$INSTDIR\ClaWus.exe"
  WriteRegStr HKCU "${KEY}" InstallLocation "$INSTDIR"
  WriteRegStr HKCU "${KEY}" UninstallString '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${KEY}" QuietUninstallString '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${KEY}" EstimatedSize 50000
  WriteRegDWORD HKCU "${KEY}" NoModify 1
  WriteRegDWORD HKCU "${KEY}" NoRepair 1
SectionEnd

; the key of a connected API, and those of further organizations of the same provider
!macro ForgetKey NAME
  nsExec::Exec '"$SYSDIR\cmdkey.exe" /delete:"ClaWus API ${NAME}"'
  Pop $0
!macroend
!macro ForgetKeys NAME
  !insertmacro ForgetKey "${NAME}"
  !insertmacro ForgetKey "${NAME}-2"
  !insertmacro ForgetKey "${NAME}-3"
  !insertmacro ForgetKey "${NAME}-4"
  !insertmacro ForgetKey "${NAME}-5"
!macroend

!macro ForgetEntry NAME
  nsExec::Exec '"$SYSDIR\cmdkey.exe" /delete:"${NAME}"'
  Pop $0
!macroend

!macro ForgetCursor ACCOUNT
  !insertmacro ForgetEntry "ClaWus Cursor ${ACCOUNT}0"
  !insertmacro ForgetEntry "ClaWus Cursor ${ACCOUNT}1"
  !insertmacro ForgetEntry "ClaWus Cursor ${ACCOUNT}2"
  !insertmacro ForgetEntry "ClaWus Cursor ${ACCOUNT}3"
!macroend

!macro ForgetAccount NUMBER
  !insertmacro ForgetCursor "${NUMBER}-"
  !insertmacro ForgetEntry "ClaWus account mistral-${NUMBER}"
  !insertmacro ForgetEntry "ClaWus account glm-${NUMBER}"
  !insertmacro ForgetEntry "ClaWus account kimi-${NUMBER}"
  !insertmacro ForgetEntry "ClaWus account minimax-${NUMBER}"
!macroend

Section Uninstall
  !insertmacro CLOSE_APP
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\settings.json"
  Delete "$INSTDIR\clawus-debug.log"
  Delete "$INSTDIR\clawus-fault.log"
  Delete "$INSTDIR\clawus-claude-snapshot.json"
  Delete "$INSTDIR\clawus-claude-*-snapshot.json"
  Delete "$INSTDIR\clawus-tokens-damaged-*"
  Delete "$INSTDIR\clawus-api.json"
  Delete "$INSTDIR\clawus-api.tmp"
  !insertmacro ForgetKeys claude
  !insertmacro ForgetKeys openai
  !insertmacro ForgetKeys openrouter
  !insertmacro ForgetKeys deepseek
  !insertmacro ForgetKeys kimi
  !insertmacro ForgetKeys mistral
  !insertmacro ForgetKeys together
  !insertmacro ForgetKeys vercel
  !insertmacro ForgetKeys xai
  !insertmacro ForgetKeys poe
  !insertmacro ForgetCursor ""                         ; the sign-ins to Cursor, and the keys given for cards
  !insertmacro ForgetEntry "ClaWus account glm"
  !insertmacro ForgetEntry "ClaWus account kimi"
  !insertmacro ForgetEntry "ClaWus account minimax"
  !insertmacro ForgetAccount 2
  !insertmacro ForgetAccount 3
  !insertmacro ForgetAccount 4
  !insertmacro ForgetAccount 5
  StrCpy $2 no
  ${If} ${FileExists} "$INSTDIR\clawus-tokens.db"
  ${AndIf} ${Cmd} `MessageBox MB_YESNO|MB_ICONQUESTION "$(Keep)" /SD IDNO IDYES`
    StrCpy $2 yes
  ${EndIf}
  ${If} $2 == no                                       ; a journal belongs to the database it is kept with
    Delete "$INSTDIR\clawus-tokens.db"
    Delete "$INSTDIR\clawus-tokens.db-journal"
  ${EndIf}
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\ClaWus.lnk"
  ReadRegDWORD $0 HKCU "${KEY}" DesktopShortcut        ; only the one this setup made
  ${If} $0 == 1
    Delete "$DESKTOP\ClaWus.lnk"
  ${EndIf}
  Delete "$LOCALAPPDATA\ClaWus\office-usage-v1.json"
  Delete "$LOCALAPPDATA\ClaWus\office-usage-v1.json.lock"
  RMDir "$LOCALAPPDATA\ClaWus"
  ; "Start with Windows" only if it starts this copy
  ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ClaWus"
  ${If} $0 == '"$INSTDIR\ClaWus.exe"'
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ClaWus"
  ${EndIf}
  DeleteRegKey HKCU "${KEY}"
SectionEnd

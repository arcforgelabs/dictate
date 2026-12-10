!include "x64.nsh"

!macro NSIS_HOOK_PREINSTALL
    ${If} $INSTDIR != "$PROGRAMFILES64\Dictate"
        MessageBox MB_OK|MB_ICONSTOP "Install Dictate in its default Program Files folder to enable live text." /SD IDOK
        Abort
    ${EndIf}
!macroend

!macro NSIS_HOOK_POSTINSTALL
    ${DisableX64FSRedirection}
    StrCpy $0 -1
    ExecWait '"$SYSDIR\regsvr32.exe" /s "$INSTDIR\engine\text-service\dictate-tsf.dll"' $0
    ${EnableX64FSRedirection}
    ${If} $0 != 0
        DetailPrint "Windows could not register live text. Dictate can still insert the final transcript."
    ${EndIf}
!macroend

!macro NSIS_HOOK_PREUNINSTALL
    ${DisableX64FSRedirection}
    ExecWait '"$SYSDIR\regsvr32.exe" /s /u "$INSTDIR\engine\text-service\dictate-tsf.dll"' $0
    ${EnableX64FSRedirection}
!macroend

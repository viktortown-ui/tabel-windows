Unicode true
RequestExecutionLevel user
SetCompressor /SOLID zlib
AllowSkipFiles off

!include "MUI2.nsh"

!ifndef APP_VERSION
  !define APP_VERSION "1.0.0"
!endif

Name "Табель"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=1049 "ProductName" "Табель"
VIAddVersionKey /LANG=1049 "ProductVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=1049 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=1049 "LegalCopyright" "© 2026 · Авторы проекта «Табель»"
!ifdef ARCHIVE_SEED
  VIAddVersionKey /LANG=1049 "FileDescription" "Табель · установщик с архивом"
!else
  VIAddVersionKey /LANG=1049 "FileDescription" "Табель · установщик для Windows"
!endif
Icon "icon.ico"
OutFile "${OUT_FILE}"
!ifdef TEST_ROOT
  InstallDir "${TEST_ROOT}"
!else
  InstallDir "$LOCALAPPDATA\Tabel"
!endif

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\app\Tabel.exe"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchInstalled
!define MUI_FINISHPAGE_RUN_TEXT "Открыть программу «Табель»"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "Russian"

Var WorkDir
Var InstallLock
Var OldAppMoved
Var NewAppPlaced
Var PendingArchive
Var NewArchivePlaced
Var ErrorText

Section "Табель"
  SetShellVarContext current
  StrCpy $InstallLock ""
  StrCpy $OldAppMoved 0
  StrCpy $NewAppPlaced 0
  StrCpy $PendingArchive ""
  StrCpy $NewArchivePlaced 0
  StrCpy $ErrorText "Не удалось подготовить папку программы."
  ClearErrors
  CreateDirectory "$INSTDIR\data"
  IfErrors failed

lock:
  System::Call 'kernel32::CreateFileW(w "$INSTDIR\data\window.lock", i 0xC0000000, i 0, p 0, i 4, i 0x80, p 0) p.r0 ?e'
  Pop $1
  StrCmp $0 -1 0 locked
  StrCmp $1 32 busy
  StrCmp $1 33 busy failed

busy:
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Закройте программу «Табель» и нажмите «Повторить»." /SD IDCANCEL IDRETRY lock
  SetErrorLevel 1
  Quit

locked:
  StrCpy $InstallLock $0
  ClearErrors
  GetTempFileName $WorkDir "$INSTDIR"
  IfErrors failed
  Delete "$WorkDir"
  IfErrors failed
  CreateDirectory "$WorkDir"
  IfErrors failed

  StrCpy $ErrorText "Не удалось распаковать программу. Проверьте свободное место на диске."
  ClearErrors
  SetOutPath "$WorkDir\program"
  File /r "${APP_DIR}\*"
  IfErrors failed
  IfFileExists "$WorkDir\program\Tabel.exe" 0 failed

!ifdef ARCHIVE_SEED
  IfFileExists "$INSTDIR\data\archive.sqlite3" prepare_install
  IfFileExists "$EXEDIR\Tabel-data-archive\archive.sqlite3" copy_portable_archive

  StrCpy $ErrorText "Не удалось подготовить базу данных из установщика."
  ClearErrors
  SetOutPath "$WorkDir"
  File /oname=archive.sqlite3 "${ARCHIVE_SEED}"
  IfErrors failed
  StrCpy $PendingArchive "$WorkDir\archive.sqlite3"
  Goto prepare_install

copy_portable_archive:
  StrCpy $ErrorText "Не удалось перенести базу из папки Tabel-data-archive рядом с установщиком. Закройте переносимую программу и проверьте, что база открывается. Исходный файл на месте."
  ClearErrors
  ExecWait '"$WorkDir\program\Tabel.exe" --initialize-archive-from "$EXEDIR\Tabel-data-archive\archive.sqlite3" --data-dir "$WorkDir\data"' $0
  IfErrors failed
  StrCmp $0 0 0 failed
  StrCpy $PendingArchive "$WorkDir\data\archive.sqlite3"
  IfFileExists "$PendingArchive" 0 failed

prepare_install:
!endif
  SetOutPath "$INSTDIR"
  IfFileExists "$INSTDIR\app" 0 place_app
  StrCpy $ErrorText "Не удалось обновить папку программы. Закройте все окна «Табель» и запустите установщик снова."
  IfFileExists "$INSTDIR\app\Tabel.exe" 0 failed
  ClearErrors
  Rename "$INSTDIR\app" "$WorkDir\backup"
  IfErrors failed
  StrCpy $OldAppMoved 1

place_app:
  StrCpy $ErrorText "Не удалось сохранить файлы программы."
  ClearErrors
  Rename "$WorkDir\program" "$INSTDIR\app"
  IfErrors failed
  StrCpy $NewAppPlaced 1

  StrCmp $PendingArchive "" shortcut
  IfFileExists "$INSTDIR\data\archive.sqlite3" shortcut
  StrCpy $ErrorText "Не удалось сохранить начальную базу данных."
  ClearErrors
  Rename "$PendingArchive" "$INSTDIR\data\archive.sqlite3"
  IfErrors failed
  StrCpy $NewArchivePlaced 1

shortcut:
  StrCpy $ErrorText "Не удалось создать ярлык на рабочем столе."
  ClearErrors
  SetOutPath "$INSTDIR\app"
  !ifdef TEST_SHORTCUT_DIR
    CreateShortCut "${TEST_SHORTCUT_DIR}\Табель.lnk" "$INSTDIR\app\Tabel.exe" '--data-dir "$INSTDIR\data"'
  !else
    CreateShortCut "$DESKTOP\Табель.lnk" "$INSTDIR\app\Tabel.exe" '--data-dir "$INSTDIR\data"'
  !endif
  IfErrors failed
  RMDir /r "$WorkDir"
  Call Unlock
  Goto done

failed:
  StrCmp $WorkDir "" show_error
  SetOutPath "$INSTDIR"
  StrCmp $NewAppPlaced 1 0 restore_previous
  ClearErrors
  Rename "$INSTDIR\app" "$WorkDir\program"
  IfErrors rollback_failed

restore_previous:
  StrCmp $OldAppMoved 1 0 clean_stage
  ClearErrors
  Rename "$WorkDir\backup" "$INSTDIR\app"
  IfErrors rollback_failed

clean_stage:
  StrCmp $NewArchivePlaced 1 0 delete_stage
  ClearErrors
  Rename "$INSTDIR\data\archive.sqlite3" "$WorkDir\rollback-archive.sqlite3"
  IfErrors rollback_failed

delete_stage:
  RMDir /r "$WorkDir"
  Goto show_error

rollback_failed:
  StrCpy $ErrorText "$ErrorText$\r$\nВременная папка сохранена. $WorkDir"

show_error:
  Call Unlock
  MessageBox MB_OK|MB_ICONSTOP "$ErrorText" /SD IDOK
  SetErrorLevel 1
  Quit

done:
SectionEnd

Function Unlock
  StrCmp $InstallLock "" unlocked
  System::Call 'kernel32::CloseHandle(p $InstallLock)'
  StrCpy $InstallLock ""
unlocked:
FunctionEnd

Function LaunchInstalled
  Exec '"$INSTDIR\app\Tabel.exe" --data-dir "$INSTDIR\data"'
FunctionEnd

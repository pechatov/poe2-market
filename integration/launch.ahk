#NoEnv
#NoTrayIcon
#SingleInstance Force
#Requires AutoHotkey >=1.1.36 <2 64-bit
SetBatchLines, -1
EnvGet, root, EXILE_UI_DATA
EnvGet, game, EXILE_UI_GAME
EnvGet, arguments, EXILE_UI_GAME_ARGS
root := StrReplace(root, "\\", "\")
SplitPath, game,, gameDir
SetWorkingDir, %gameDir%
Run, % """" game """ " arguments, %gameDir%, UseErrorLevel, gamePID
If ErrorLevel
    ExitApp, 1
started := A_TickCount
Loop
{
    If WinExist("ahk_class POEWindowClass")
        Break
    Process, Exist, %gamePID%
    If !ErrorLevel
        ExitApp, 3
    If (A_TickCount - started > 180000)
        ExitApp, 2
    Sleep, 250
}
WinGet, gamePID, PID, ahk_class POEWindowClass
Sleep, 5000
Run, % """" A_AhkPath """ /ErrorStdOut """ root "\app\Exile UI.ahk""", % root "\app", UseErrorLevel, overlayPID
If !ErrorLevel && FileExist(root "\integration\watch-overlay.ahk")
    Run, % """" A_AhkPath """ /ErrorStdOut """ root "\integration\watch-overlay.ahk""", % root "\app", UseErrorLevel
If FileExist(root "\integration\linux-inventory.ahk")
    Run, % """" A_AhkPath """ /ErrorStdOut """ root "\integration\linux-inventory.ahk""", % root "\app", UseErrorLevel
Process, WaitClose, %gamePID%
DetectHiddenWindows, On
WinClose, % root "\app\Exile UI.ahk ahk_class AutoHotkey"
Sleep, 1500
Process, Exist, %overlayPID%
If ErrorLevel
    Process, Close, %overlayPID%
; A partially initialized overlay can leave its secondary thread alive.
WinGet, scripts, List, ahk_class AutoHotkey
Loop, %scripts%
{
    hwnd := scripts%A_Index%
    WinGetTitle, title, ahk_id %hwnd%
    If InStr(title, root "\app\")
    {
        WinGet, childPID, PID, ahk_id %hwnd%
        WinClose, ahk_id %hwnd%
        Process, WaitClose, %childPID%, 2
        If ErrorLevel
            Process, Close, %childPID%
    }
}
ExitApp

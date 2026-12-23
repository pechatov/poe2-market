#NoEnv
#NoTrayIcon
#SingleInstance Ignore
#Requires AutoHotkey >=1.1.36 <2 64-bit
DetectHiddenWindows, On
SetTitleMatchMode, 1
EnvGet, root, EXILE_UI_DATA
root := StrReplace(root, "\\", "\")
script := root "\app\Exile UI.ahk"
title := script " - AutoHotkey ahk_class AutoHotkey"
game := WinExist("ahk_class POEWindowClass")
If !game || !root || !FileExist(script)
    ExitApp
SetTimer, CheckDuplicateFrames, 2000
last := 0, failures := 0, restarts := 0
Loop
{
    Sleep, 5000
    If !WinExist("ahk_id " game)
        ExitApp
    hwnd := WinExist(title)
    If (!hwnd || hwnd != last)
    {
        last := hwnd, failures := 0
        Continue
    }
    ; WM_NULL checks the message pump without activating the window or sending keys.
    WinGet, pid, PID, ahk_id %hwnd%
    SendMessage, 0, 0, 0,, ahk_id %hwnd%,,,, 1000
    If (ErrorLevel != "FAIL" || !pid)
    {
        failures := 0
        Continue
    }
    failures++
    If (failures < 5)
        Continue
    failures := 0
    If !WinExist("ahk_id " game) || (WinExist(title) != hwnd)
        Continue
    WinGet, current, PID, ahk_id %hwnd%
    WinGet, exe, ProcessPath, ahk_id %hwnd%
    If (current != pid || exe != A_AhkPath || !DllCall("IsWindowEnabled", "Ptr", hwnd))
        Continue
    If (restarts >= 2 && A_TickCount - lastRestart < 600000)
        Continue
    If (A_TickCount - lastRestart >= 600000)
        restarts := 0
    SendMessage, 0, 0, 0,, ahk_id %hwnd%,,,, 1500
    If (ErrorLevel != "FAIL" || WinExist(title) != hwnd)
        Continue
    Process, Close, %pid%
    Process, WaitClose, %pid%, 4
    If ErrorLevel
        Continue
    Sleep, 1500
    If !WinExist("ahk_id " game) || WinExist(title)
        Continue
    Run, % """" A_AhkPath """ /ErrorStdOut """ script """", % root "\app", UseErrorLevel, newPID
    result := ErrorLevel, lastRestart := A_TickCount, restarts++
    FileAppend, % "[" A_Now "] Overlay stalled. PID " pid " replaced by " newPID " result " result Chr(13) Chr(10), % root "\app\data\log.txt"
}

CheckDuplicateFrames()
{
    local
    global root, game
    static missed := {}, retryAfter := {}
    previous := missed, missed := {}
    If !WinActive("ahk_id " game) || DllCall("IsIconic", "Ptr", game)
        Return
    worker := WinExist(root "\app\modules\_secondary thread.ahk - AutoHotkey ahk_class AutoHotkey")
    If !worker
        Return
    WinGet, owner, PID, ahk_id %worker%
    DetectHiddenWindows, Off
    If !owner || WinExist("LLK-UI: Clone-Frames Borders")
        Return
    WinGet, wins, List, _secondary thread.ahk ahk_class AutoHotkeyGUI ahk_pid %owner%
    If !wins
        Return
    frames := DuplicateFrameSources(root "\app\ini 2\clone frames.ini")
    Loop, %wins%
    {
        h := wins%A_Index%
        WinGet, style, ExStyle, ahk_id %h%
        If ((style & 0x80028) != 0x80028 || A_TickCount < retryAfter[h])
            Continue
        WinGetPos, x, y, w, height, ahk_id %h%
        frame := frames[x "," y "," w "," height]
        If !IsObject(frame) || !DuplicateFrameMissing(frame, x, y, w, height)
            Continue
        missed[h] := frame.name
        If (previous[h] != frame.name || !WinActive("ahk_id " game))
            Continue
        If !WinExist("ahk_id " h " ahk_pid " owner " ahk_class AutoHotkeyGUI")
            Continue
        ; Wine can lose a layered surface while the window is still visible.
        ; The next Cloneframes_Show redraws it with NA if the area allows it.
        If DllCall("ShowWindowAsync", "Ptr", h, "Int", 0)
        {
            retryAfter[h] := A_TickCount + 30000
            FileAppend, % "[" A_Now "] Duplicate Frames redraw requested for " frame.name Chr(13) Chr(10), % root "\app\data\log.txt"
        }
    }
}

DuplicateFrameSources(file)
{
    local
    frames := {}
    IniRead, sections, %file%
    For _, name in StrSplit(sections, Chr(10), Chr(13))
    {
        If (name = "settings" || name = "")
            Continue
        IniRead, lines, %file%, %name%
        config := {}
        For _, line in StrSplit(lines, Chr(10), Chr(13))
        {
            pair := StrSplit(line, "=", " ")
            config[pair[1]] := pair[2]
        }
        ; Only opaque, unscaled clones should match the original pixels.
        If (config.enable != 1 || config.opacity != 5 || config["scaling x-axis"] != 100 || config["scaling y-axis"] != 100)
            Continue
        key := config["target x-coordinate"] "," config["target y-coordinate"] "," config["frame-width"] "," config["frame-height"]
        frames[key] := {name: name, x: config["source x-coordinate"], y: config["source y-coordinate"]}
    }
    Return frames
}

DuplicateFrameMissing(frame, x, y, w, height)
{
    local
    static points := [[0.15,0.4], [0.75,0.6], [0.35,0.55], [0.55,0.32]]
    dc := DllCall("GetDC", "Ptr", 0, "Ptr")
    If !dc
        Return false
    different := 0, similar := 0
    For _, point in points
    {
        dx := Floor(w * point[1]), dy := Floor(height * point[2])
        a := DllCall("GetPixel", "Ptr", dc, "Int", frame.x + dx, "Int", frame.y + dy, "UInt")
        b := DllCall("GetPixel", "Ptr", dc, "Int", x + dx, "Int", y + dy, "UInt")
        If (a = 0xFFFFFFFF || b = 0xFFFFFFFF)
            Break
        If (Abs((a & 255) - (b & 255)) + Abs(((a >> 8) & 255) - ((b >> 8) & 255)) + Abs((a >> 16) - (b >> 16)) > 48)
            different++
        Else
            similar++
        If (similar >= 2 || different >= 3)
            Break
    }
    DllCall("ReleaseDC", "Ptr", 0, "Ptr", dc)
    Return different >= 3
}

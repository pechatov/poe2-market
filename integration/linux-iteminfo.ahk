; Wine paints the progress controls over the labels. Draw each bar in the
; label's own DC and keep the label as the target for modifier clicks.
LinuxItemPrepare(window)
{
    local
    global vars
    static registered := 0
    If !registered
        OnMessage(0x138, "LinuxItemColor"), registered := 1
    oldHidden := A_DetectHiddenWindows
    DetectHiddenWindows, On
    cells := {}, labels := {}, targets := {}
    WinGet, controls, ControlListHwnd, ahk_id %window%
    Loop, Parse, controls, `n
    {
        c := A_LoopField
        WinGetClass, class, ahk_id %c%
        WinGet, style, Style, ahk_id %c%
        If !(style & 0x10000000)
            Continue
        ControlGetPos, x, y, w, h,, ahk_id %c%
        pos := x "," y "," w "," h
        If (class = "Static")
            labels[pos] := c
        Else If (class = "msctls_progress32") && (style & 0x800000)
        {
            DllCall("ShowWindow", "Ptr", c, "Int", 0)
            If !(label := labels[pos])
                Continue
            WinGet, labelStyle, Style, ahk_id %label%
            If ((labelStyle & 0x1F) = 14)
                Continue
            ; PBM_GETBARCOLOR, PBM_GETRANGE and PBM_GETPOS.
            SendMessage, 0x40F, 0, 0,, ahk_id %c%
            color := ErrorLevel & 0xFFFFFF
            SendMessage, 0x407, 1, 0,, ahk_id %c%
            low := ErrorLevel << 32 >> 32
            SendMessage, 0x407, 0, 0,, ahk_id %c%
            high := ErrorLevel << 32 >> 32
            SendMessage, 0x408, 0, 0,, ahk_id %c%
            value := ErrorLevel << 32 >> 32
            fraction := high > low ? Max(0, Min(1, (value - low) / (high - low))) : 0
            cells[label + 0] := {color: color, fraction: fraction}
            targets[c + 0] := label
        }
    }
    DetectHiddenWindows, %oldHidden%
    For _, group in [vars.hwnd.iteminfo, vars.hwnd.iteminfo.inverted_mods]
        For key, id in group
            If !IsObject(id) && targets.HasKey(id + 0)
                group[key] := targets[id + 0]
    vars.iteminfo.linuxCells := cells
}

LinuxItemColor(dc, label, msg, window)
{
    local
    global vars
    If (window != vars.hwnd.iteminfo.main) || !IsObject(cell := vars.iteminfo.linuxCells[label])
        Return
    VarSetCapacity(rect, 16, 0)
    DllCall("GetClientRect", "Ptr", label, "Ptr", &rect)
    brush := DllCall("GetStockObject", "Int", 18, "Ptr")
    DllCall("SetDCBrushColor", "Ptr", dc, "UInt", 0x121212)
    DllCall("FillRect", "Ptr", dc, "Ptr", &rect, "Ptr", brush)
    NumPut(Round(NumGet(rect, 8, "Int") * cell.fraction), rect, 8, "Int")
    DllCall("SetDCBrushColor", "Ptr", dc, "UInt", cell.color)
    DllCall("FillRect", "Ptr", dc, "Ptr", &rect, "Ptr", brush)
    luma := (cell.color & 255) * 0.3 + ((cell.color >> 8) & 255) * 0.59 + (cell.color >> 16) * 0.11
    DllCall("SetTextColor", "Ptr", dc, "UInt", cell.fraction = 1 && luma > 142 ? 0 : 0xFFFFFF)
    DllCall("SetBkMode", "Ptr", dc, "Int", 1)
    Return DllCall("GetStockObject", "Int", 5, "Ptr")
}

LinuxSettings()
{
    LLK_Log("Linux: opening settings")
    Settings_menu("general", 0, 0)
}

; Wine paints later-added background controls (disabled full progress bars in v1.65
; and Gui_BackgroundPanel SS_BITMAP Pic controls in v1.66+) above the labels/icons
; they decorate. Hide those overlapping backgrounds while preserving text, icons,
; real progress meters, and color swatches.
LinuxPaint()
{
    local
    global vars
    static pid := DllCall("GetCurrentProcessId")
    LinuxCampaign()
    request := A_ScriptDir "\..\settings.request"
    If FileExist(request)
    {
        FileDelete, %request%
        LinuxSettings()
    }
    WinGet, windows, List, ahk_pid %pid%
    Loop, %windows%
    {
        hwnd := windows%A_Index%, changed := 0, labels := [], pics := [], backgrounds := []
        If (hwnd = vars.hwnd.iteminfo.main) || (hwnd = vars.hwnd.stash.main) || (hwnd = vars.hwnd.actdecoder.main)
            Continue
        WinGetPos,,, winW, winH, ahk_id %hwnd%
        WinGet, controls, ControlListHwnd, ahk_id %hwnd%
        Loop, Parse, controls, `n
        {
            control := A_LoopField
            If !DllCall("IsWindowVisible", "Ptr", control)
                Continue
            WinGetClass, class, ahk_id %control%
            ControlGetPos, x, y, w, h,, ahk_id %control%
            If (class = "Static")
            {
                WinGet, style, Style, ahk_id %control%
                ; SS_BITMAP (0x0E) = Pic control; other Static controls are text labels.
                If ((style & 0x1F) = 0x0E)
                    pics.Push({"hwnd": control, "x": x, "y": y, "w": w, "h": h})
                Else
                    labels.Push({"x": x, "y": y, "w": w, "h": h})
            }
            Else If (class = "msctls_progress32")
            {
                WinGet, style, Style, ahk_id %control%
                SendMessage, 0x408, 0, 0,, ahk_id %control%
                If (style & 0x08000000) && (ErrorLevel = 100)
                    backgrounds.Push({"hwnd": control, "x": x, "y": y, "w": w, "h": h})
            }
        }
        For index, bg in backgrounds
            For index2, label in labels
                If (bg.x < label.x + label.w && bg.x + bg.w > label.x
                 && bg.y < label.y + label.h && bg.y + bg.h > label.y)
                {
                    DllCall("ShowWindow", "Ptr", bg.hwnd, "Int", 0)
                    changed := 1
                    Break
                }
        ; Hide SS_BITMAP Pic backgrounds that cover text labels, earlier icon Pics,
        ; or the entire window (Gui_BackgroundPanel added last in v1.66+).
        For i, pic in pics
        {
            hide := 0
            If (winW > 0 && winH > 0 && pic.x <= 2 && pic.y <= 2 && pic.w >= winW - 4 && pic.h >= winH - 4 && (labels.Length() > 0 || pics.Length() > 1))
                hide := 1
            If !hide
                For _, label in labels
                    If (pic.x < label.x + label.w && pic.x + pic.w > label.x
                     && pic.y < label.y + label.h && pic.y + pic.h > label.y)
                    {
                        hide := 1
                        Break
                    }
            If !hide
                Loop, % i - 1
                {
                    prev := pics[A_Index]
                    If (pic.x <= prev.x + 2 && pic.y <= prev.y + 2
                     && pic.x + pic.w >= prev.x + prev.w - 2
                     && pic.y + pic.h >= prev.y + prev.h - 2)
                    {
                        hide := 1
                        Break
                    }
                }
            If hide
            {
                DllCall("ShowWindow", "Ptr", pic.hwnd, "Int", 0)
                changed := 1
            }
        }
        If changed
            WinSet, Redraw,, ahk_id %hwnd%
    }
}

LinuxCampaign()
{
    local
    global vars, settings, db
    static previous, locked, tracking
    If !vars.poe_version || vars.general.gui_hide || vars.actdecoder.tab || vars.leveltracker.wait
        Return
    area := vars.log.areaID
    If !area || (area = previous) || !WinActive("ahk_id " vars.hwnd.poe_client)
        Return
    previous := area
    If !IsObject(db.leveltracker) && settings.features.leveltracker
        DB_Load("leveltracker")

    campaign := db.leveltracker.areaIDs.HasKey(area) && !RegExMatch(area, "i)^(g_endgame_town|g3_10)$")
    If settings.features.leveltracker && campaign
    {
        If !vars.leveltracker.guide.import.Count()
            Leveltracker_Load()
        If vars.leveltracker.guide.import.Count() && (!tracking || !vars.hwnd.leveltracker.main)
            Leveltracker_Progress("init")
        tracking := 1
    }
    Else If tracking
    {
        If vars.hwnd.leveltracker.main
            Leveltracker_Toggle("hide")
        tracking := 0
    }

    ; The native log loop updates pinned layouts when the zone changes.
    If settings.features.actdecoder && !locked && vars.actdecoder.zone_layouts.HasKey(area)
    {
        locked := 1, vars.actdecoder.layouts_lock := 1
        Actdecoder_ZoneLayouts(2)
    }
    If campaign
        LLK_Log("Campaign: " area " level=" vars.log.level " guide=" vars.leveltracker.guide.progress " next=" vars.leveltracker.guide.target_area " layouts=" vars.actdecoder.loaded.Count())
}

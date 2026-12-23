; Paint the stash backgrounds under the transparent labels. Wine otherwise
; covers the prices, icons and chart with disabled progress controls.
LinuxStashPrepare(window)
{
    local
    global vars
    static registered := 0
    If !registered
        OnMessage(0x14, "LinuxStashErase"), registered := 1
    oldHidden := A_DetectHiddenWindows
    DetectHiddenWindows, On
    layers := []
    WinGet, controls, ControlListHwnd, ahk_id %window%
    Loop, Parse, controls, `n
    {
        c := A_LoopField
        WinGetClass, class, ahk_id %c%
        If (class != "msctls_progress32")
            Continue
        WinGet, style, Style, ahk_id %c%
        If !(style & 0x10000000)
            Continue
        ControlGetPos, x, y, w, h,, ahk_id %c%
        ; PBM_GETPOS, then PBM_GETBARCOLOR or PBM_GETBKCOLOR.
        SendMessage, 0x408, 0, 0,, ahk_id %c%
        msg := ErrorLevel ? 0x40F : 0x40E
        SendMessage, %msg%, 0, 0,, ahk_id %c%
        color := ErrorLevel & 0xFFFFFF
        layers.Push([x, y, x+w, y+h, color])
        DllCall("ShowWindow", "Ptr", c, "Int", 0)
    }
    DetectHiddenWindows, %oldHidden%
    vars.hwnd.stash.layers := layers
}

LinuxStashErase(dc, lParam, msg, window)
{
    local
    global vars
    If (window != vars.hwnd.stash.main) || !IsObject(layers := vars.hwnd.stash.layers)
        Return
    VarSetCapacity(rect, 16, 0)
    DllCall("GetClientRect", "Ptr", window, "Ptr", &rect)
    brush := DllCall("GetStockObject", "Int", 18, "Ptr")
    DllCall("SetDCBrushColor", "Ptr", dc, "UInt", 0x800080)
    DllCall("FillRect", "Ptr", dc, "Ptr", &rect, "Ptr", brush)
    ; The detail panel is added after its chart and must be painted first.
    Loop, % layers.Length()
    {
        layer := layers[layers.Length() - A_Index + 1]
        Loop, 4
            NumPut(layer[A_Index], rect, (A_Index - 1) * 4, "Int")
        DllCall("SetDCBrushColor", "Ptr", dc, "UInt", layer.5)
        DllCall("FillRect", "Ptr", dc, "Ptr", &rect, "Ptr", brush)
    }
    Return 1
}

; Sample the artwork above the slots, outside the price labels. Coordinates
; are relative to a 1440p client with a second row of stash tabs.
LinuxStashTab()
{
    local
    global vars, settings
    static points := [[51,259], [77,264], [145,238], [200,272], [705,265], [813,269], [758,239], [83,228]]
    static layouts := {breach: [0x141215,0x191519,0x211D21,0x352F36,0x554B57,0x251F25,0x282429,0x1C191D]
        , ritual: [0x191817,0x3C3430,0x29231F,0x8C6356,0x5A4A42,0x413B37,0x514038,0x131311]
        , delirium: [0x3C3C3A,0x312F2D,0x2F2E2C,0x302F2D,0x30302D,0x353533,0x2E2C2A,0x2F2D2B]
        , essences: [0x262832,0x221414,0x191615,0x796F5C,0x256755,0x1D2835,0x373743,0x1B1C22]
        , expedition: [0x182D3B,0x121417,0x141516,0x31353A,0x262727,0x171B1D,0x252527,0x36393C]
        , abyss: [0x090909,0x1D1C19,0x1A1A18,0x1A1A19,0x1D1D1C,0x22201D,0x2C2C2A,0x1A1A19]}
    scale := vars.client.h / 1440, top := Round(173 * scale)
    bmp := Gdip_BitmapFromScreen(vars.client.x "|" vars.client.y + top "|" Round(830 * scale) "|" Round(125 * scale))
    If (bmp <= 0)
        Return
    result := LinuxRuneTab(bmp, scale, top)
    If result
    {
        Gdip_DisposeImage(bmp)
        Return result
    }
    samples := []
    For _, p in points
        samples.Push(Gdip_GetPixel(bmp, Round(p.1 * scale), Round(p.2 * scale) - top))
    result := ""
    For tab, colors in layouts
    {
        If !settings.stash[tab].in_folder
            Continue
        hits := 0
        For i, color in colors
        {
            pixel := samples[i]
            If (Abs((pixel & 255) - (color & 255)) <= 7 && Abs(((pixel >> 8) & 255) - ((color >> 8) & 255)) <= 7
             && Abs(((pixel >> 16) & 255) - (color >> 16)) <= 7)
                hits++
        }
        If (hits >= 6)
        {
            result := tab
            Break
        }
    }
    If (result = "breach")
    {
        ; The active selector has an orange underline.
        left := (Gdip_GetPixel(bmp, Round(284 * scale), Round(279 * scale) - top) >> 16) & 255
        right := (Gdip_GetPixel(bmp, Round(518 * scale), Round(279 * scale) - top) >> 16) & 255
        result := left > right + 35 ? "breach" : right > left + 35 ? "wombgifts" : ""
    }
    Gdip_DisposeImage(bmp)
    Return result
}

LinuxStashOpen(tab)
{
    local
    global vars
    If vars.hwnd.stash.main
        Stash_Close()
    If (tab = "wombgifts")
        LLK_ToolTip("No poe.ninja prices for Wombgifts", 2,,,, "Yellow")
    Else If tab
    {
        vars.stash.resetHover := 1
        Stash(tab)
    }
}

LinuxStashHeader()
{
    local
    global vars, settings
    If !vars.poe_version || !settings.features.stash || !vars.hwnd.stash.main || !WinActive("ahk_id " vars.hwnd.poe_client)
        Return 0
    If !LinuxIsRuneTab(vars.stash.active) && !RegExMatch(vars.stash.active, "^(essences|breach|ritual|delirium|expedition|abyss|currency1)$")
        Return 0
    MouseGetPos, x, y
    x := (x - vars.client.x) * 1440 / vars.client.h, y := (y - vars.client.y) * 1440 / vars.client.h
    dy := settings.stash.runes1.in_folder ? 47 : 0
    Return (LinuxIsRuneTab(vars.stash.active) && x >= 235 && x <= 653 && y >= 175 + dy && y <= 250 + dy)
        || (x >= 20 && x <= 868 && y >= 123 && y <= 215)
        || (vars.stash.active = "breach" && x >= 222 && x <= 665 && y >= 238 && y <= 288)
}

LinuxStashSwitch()
{
    local
    global vars
    If !vars.hwnd.stash.main || !WinActive("ahk_id " vars.hwnd.poe_client)
        Return
    tab := LinuxStashTab()
    If (tab != vars.stash.active)
        LinuxStashOpen(tab)
}

LinuxIsRuneTab(tab)
{
    Return RegExMatch(tab, "^(runes1|runes2|soulcores|idols|ancientaugments)$")
}

LinuxRuneTab(bmp, scale, top)
{
    local
    global settings
    static tabs := ["runes1", "runes2", "soulcores", "idols", "ancientaugments"]
    static glyphs := [[[265,226],[275,191],[285,191],[295,216]]
        , [[343,206],[368,196],[373,191],[378,211]]
        , [[431,211],[436,206],[441,201],[441,226]]
        , [[509,201],[509,221],[514,221],[519,211]]
        , [[592,201],[592,221],[607,196],[607,221]]]
    dy := settings.stash.runes1.in_folder ? 47 : 0
    matches := 0, best := 605, result := ""
    For i, points in glyphs
    {
        hits := 0
        For _, p in points
        {
            c := Gdip_GetPixel(bmp, Round(p.1 * scale), Round((dy + p.2) * scale) - top)
            If (((c >> 8) & 255) > 195 && ((c >> 16) & 255) > 195)
                hits++
        }
        If (hits >= 2)
            matches++
        ; Sample the orange line below the active icon, away from its hover glow.
        red := 0, blue := 0
        For _, dx in [-12, 0, 12]
        {
            c := Gdip_GetPixel(bmp, Round((279 + (i-1)*83 + dx)*scale), Round((239 + dy)*scale) - top)
            red += (c >> 16) & 255
            blue += c & 255
        }
        If (red > best && red - blue > 375)
            best := red, result := tabs[i]
    }
    Return matches >= 4 ? result : ""
}

LinuxRunePrices(tab, league)
{
    local
    global vars, json
    static snapshot, modified
    If !LinuxIsRuneTab(tab)
        Return 0
    EnvGet, spool, EXILE_UI_OCR
    path := spool "\..\stash-runes.json"
    FileGetTime, stamp, %path%
    If !stamp
        Return 0
    If (stamp != modified)
    {
        FileRead, raw, *P65001 %path%
        Try data := Json.Load(raw)
        Catch
            Return 0
        If !IsObject(data.prices)
            Return 0
        snapshot := data, modified := stamp
    }
    now := A_NowUTC
    EnvSub, now, 19700101000000, Seconds
    If (snapshot.league != StrReplace(league, "%20", " ") || now - snapshot.stamp > 7200)
        Return 0
    For item, val in vars.stash[tab]
    {
        If !IsObject(val) || !val.ID
            Continue
        quote := snapshot.prices[val.ID]
        val.missing := !IsObject(quote)
        val.prices := val.missing ? [0,0,0] : quote.Clone()
        val.source := ["ninja", []]
    }
    Return 1
}

; Tesseract bridge: only the requested screenshot crosses to the local worker.
LinuxOCR(hBitmap)
{
    local
    EnvGet, spool, EXILE_UI_OCR
    If !spool
        Return ""
    id := DllCall("GetCurrentProcessId") "-" A_TickCount
    base := spool "\" id
    bitmap := Gdip_CreateBitmapFromHBITMAP(hBitmap)
    result := Gdip_SaveBitmapToFile(bitmap, base ".png")
    Gdip_DisposeImage(bitmap)
    If result
        Return ""
    FileAppend,, % base ".ready"
    started := A_TickCount
    While !FileExist(base ".txt") && A_TickCount - started < 12000
        Sleep, 25
    FileRead, text, % "*P65001 " base ".txt"
    FileDelete, % base ".*"
    Return text
}

LinuxRuneReward(text)
{
    local
    ; Ignore pieces of the frame outside the reward. Keep level parentheses.
    text := RegExReplace(text, "[^a-zA-Z0-9)]+$")
    If RegExMatch(text, "i)(?:^|[^a-z0-9])([\dilo]{1,3})\s*x\s*([a-z].{2,})$", reward)
        Return reward1 "x " reward2
    ; Unlevelled gems can appear without a stack size.
    If RegExMatch(text, "i)\bUncut (Skill|Spirit|Support) Gem$", gem)
        Return gem
    Return ""
}

LinuxRuneRow(bitmap, width, y, height)
{
    local
    ; A short row has pale paper followed by a dark gap. Keep its place
    ; if OCR missed it, so later prices stay aligned with their rewards.
    hits := 0
    Loop, 12
    {
        x := Round(width * (0.40 + A_Index * 0.045))
        paper := (Gdip_GetPixel(bitmap, x, y + Round(height * 0.21)) >> 8) & 255
        gap := (Gdip_GetPixel(bitmap, x, y + Round(height * 0.94)) >> 8) & 255
        If (paper > 195 && paper - gap > 40)
            hits++
    }
    Return hits >= 7
}

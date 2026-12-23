LinuxCraftURL(paste, poe2)
{
    local
    paste := StrReplace(paste, Chr(13))
    ; Stash notes can contain private text unrelated to crafting.
    paste := RegExReplace(paste, "is)\n(?:--------\n)?Note:.*\z", "",, 1)
    paste := Trim(paste, " " Chr(10))
    If !RegExMatch(paste, "^Item Class: [^\n]+\nRarity: [^\n]+\n[^\n]+\n") || !InStr(paste, Chr(10) "--------")
        Return ""
    size := StrPut(paste, "UTF-8") - 1
    VarSetCapacity(buffer, size + 1)
    StrPut(paste, &buffer, size + 1, "UTF-8")
    url := "https://beta.craftofexile.com/?game=poe" (poe2 ? "2" : "1") "&eimport="
    Loop, %size%
    {
        b := NumGet(buffer, A_Index - 1, "UChar")
        url .= (b >= 48 && b <= 57 || b >= 65 && b <= 90 || b >= 97 && b <= 122 || InStr("-._~", Chr(b))) ? Chr(b) : Format("%{:02X}", b)
    }
    Return url
}

#!/usr/bin/env python3
"""Apply version-checked Wine fixes; refuse unfamiliar upstream code."""
import json
from pathlib import Path
import sys

app = Path(sys.argv[1])
def patch(relative, replacements):
    path = app / relative
    text = path.read_text(encoding='utf-8-sig')
    for before, after in replacements:
        if after in text:
            continue
        if isinstance(before, tuple):
            # Accept either the pinned source or an earlier Linux patch.
            before = next((variant for variant in before if variant in text), before[0])
        if text.count(before) != 1:
            sys.exit(f'Unsupported Exile UI source: {relative}: {before[:60]}')
        text = text.replace(before, after, 1)
    path.write_text(text, encoding='utf-8-sig')

patch('modules/_ocr thread.ahk', [
    ('#Include data\\JSON.ahk', '#Include data\\JSON.ahk\n#Include %A_WorkingDir%\\..\\integration\\linux-ocr.ahk'),
    ('hbmBitmap := Gdip_CreateHBITMAPFromBitmap(pBitmap, 0), pIRandomAccessStream := HBitmapToRandomAccessStream(hbmBitmap), Gdip_DisposeImage(pBitmap)\n\ttext := ocr_uwp(pIRandomAccessStream, (english ? "en" : "FirstAvailable")), ObjRelease(pIRandomAccessStream)',
     'hbmBitmap := Gdip_CreateHBITMAPFromBitmap(pBitmap, 0), Gdip_DisposeImage(pBitmap)\n\ttext := LinuxOCR(hbmBitmap)'),
    ('pIRandomAccessStream := HBitmapToRandomAccessStream(high_tier ? hbmBitmap_clone : hbmBitmap_clone1), text := ocr_uwp(pIRandomAccessStream, (english ? "en" : "FirstAvailable")), ObjRelease(pIRandomAccessStream)',
     'text := LinuxOCR(high_tier ? hbmBitmap_clone : hbmBitmap_clone1)'),
])
patch('modules/_functions.ahk', [
    ('If (A_TickCount >= start + 3000)\n\t\t\t\tocr_failed := 1',
     'If (A_TickCount >= start + 15000)\n\t\t\t\tocr_failed := 1'),
])
patch('modules/act-decoder.ahk', [
    ('If !GetKeyVK(hotkey)', 'If Blank(hotkey) || !GetKeyVK(hotkey)'),
])
patch('Exile UI.ahk', [
    # A tray icon opens a floating Wine notification area over the game.
    ('#NoEnv\n#SingleInstance Force', '#NoEnv\n#NoTrayIcon\n#SingleInstance Force'),
    (r'Menu, Tray, Icon, img\GUI\tray.ico', '; Exile UI settings are available through F2.'),
    ('WinWait, ahk_pid %PID%,, 1.5', 'WinWait, ahk_pid %PID%,, 8'),
    ('If !settings.general.dev\n\tWinWaitActive, ahk_group poe_window',
     'If !settings.general.dev\n{\n\tWinActivate, ahk_group poe_window\n\tWinWaitActive, ahk_group poe_window\n}'),
    ('LLK_Log("+++ tool is running +++")', 'LLK_Log("+++ tool is running +++")\nSetTimer, LinuxPaint, 250'),
    ('#Include modules\\_functions.ahk', '#Include %A_ScriptDir%\\..\\integration\\linux-hotkeys.ahk\n#Include modules\\_functions.ahk'),
])
patch('modules/hotkeys.ahk', [
    ('Hotkey, % "~" Hotkeys_Convert(settings.hotkeys.menuwidget), Gui_MenuWidget, On',
     'Hotkey, % "~" Hotkeys_Convert(settings.hotkeys.menuwidget), LinuxSettings, On'),
])
# Wine PrintWindow returns black for Vulkan. Capture the game client from the
# shared Wine desktop, including when Hyprland has scaled the outer window.
patch('data/External Functions.ahk', [
    ('      thisFlag := 1', '''      thisFlag := 1
      WinGetClass, gameClass, ahk_id %hwnd%
      If (gameClass = "POEWindowClass")
      {
         DllCall("ClientToScreen", "Ptr", hwnd, "Ptr", &rc)
         Return Gdip_BitmapFromScreen(NumGet(rc, 0, "Int") "|" NumGet(rc, 4, "Int") "|" Width "|" Height)
      }'''),
])

# A tap often ends before OCR finishes. Keep the prices visible without
# blocking the omni-key or holding Ctrl after the physical key was released.
patch('modules/omni-key.ahk', [
    ('''		If !WinExist("OCR debug")
			Runeshape_OCR()

		If settings.runeshaping.hold_ctrl
			SendInput, {LControl down}
		Omni_Release(), active := 1
		If settings.runeshaping.hold_ctrl
			SendInput, {LControl up}
		LLK_Overlay(vars.hwnd.runeshaping.main, "destroy"), vars.hwnd.runeshaping := ""''',
     '''		LinuxRuneClose()
		If !WinExist("OCR debug")
			Runeshape_OCR()

		held := vars.hwnd.runeshaping.main && GetKeyState(vars.omnikey.hotkey, "P")
		ctrl := held && settings.runeshaping.hold_ctrl && !GetKeyState("Ctrl", "P")
		If ctrl
			SendInput, {LControl down}
		Omni_Release(), active := 1
		If ctrl
			SendInput, {LControl up}
		If held
			LinuxRuneClose()
		Else If vars.hwnd.runeshaping.main
			SetTimer, LinuxRuneClose, -6000'''),
    ('Omni_Release()\n{', '''LinuxRuneClose()
{
	global vars
	SetTimer, LinuxRuneClose, Off
	If vars.hwnd.runeshaping.main
		LLK_Overlay(vars.hwnd.runeshaping.main, "destroy"), vars.hwnd.runeshaping := ""
}

Omni_Release()
{'''),
])

# Follow the game on first use. An explicit Exile UI league always wins.
patch('Exile UI.ahk', [
    ('settings.general.league := league := !Blank(check := ini.settings.league)',
     '''If vars.poe_version && Blank(ini.settings.league) && FileExist(vars.system.config)
	{
		IniRead, selectedLeague, % vars.system.config, UI, league_selected, %A_Space%
		For mode, leagues in vars.leagues
			For key, name in leagues.trade
				If (name = selectedLeague)
					ini.settings.league := mode "|trade|" key
	}
	settings.general.league := league := !Blank(check := ini.settings.league)'''),
])

# Wine returns an empty bitmap if the source extends beyond the X11 window.
# Read the header and OCR region directly, even on a tiled Wine desktop.
patch('modules/screen-checks.ahk', [
    ('If (Gdip_ImageSearch(pHaystack, pNeedle, LIST, x1, y1, x2, y2, vars.imagesearch.variation,, 1, 1) > 0)',
     '''If InStr(val, "runeshaping") && !settings_menu
		{
			header := Gdip_BitmapFromScreen((vars.client.x + x1) "|" (vars.client.y + y1) "|" (x2 - x1) "|" (y2 - y1))
			match := Gdip_ImageSearch(header, pNeedle, LIST, 0, 0, 0, 0, vars.imagesearch.variation)
			Gdip_DisposeImage(header)
			LIST := x1 "," y1
		}
		Else match := Gdip_ImageSearch(pHaystack, pNeedle, LIST, x1, y1, x2, y2, vars.imagesearch.variation,, 1, 1)
		If (match > 0)'''),
])
patch('modules/_ocr thread.ahk', [
    ('''	pBitmap := Gdip_BitmapFromHWND(poe_client.1, 1)
	If blackbars
		pBitmap_copy := Gdip_CloneBitmapArea(pBitmap, blackbars.1, blackbars.2, blackbars.3, blackbars.4,, 1), Gdip_DisposeImage(pBitmap), pBitmap := pBitmap_copy
	pBitmap_cropped := Gdip_CloneBitmapArea(pBitmap, clip.1, clip.2, clip.3, clip.4,, 1)
	Gdip_DisposeBitmap(pBitmap), pBitmap := pBitmap_cropped''',
     '''	If runeshaping
	{
		VarSetCapacity(origin, 8, 0)
		DllCall("ClientToScreen", "Ptr", poe_client.1, "Ptr", &origin)
		left := NumGet(origin, 0, "Int") + clip.1 + (blackbars ? blackbars.1 : 0)
		top := NumGet(origin, 4, "Int") + clip.2 + (blackbars ? blackbars.2 : 0)
		pBitmap := Gdip_BitmapFromScreen(left "|" top "|" clip.3 "|" clip.4)
	}
	Else
	{
		pBitmap := Gdip_BitmapFromHWND(poe_client.1, 1)
		If blackbars
			pBitmap_copy := Gdip_CloneBitmapArea(pBitmap, blackbars.1, blackbars.2, blackbars.3, blackbars.4,, 1), Gdip_DisposeImage(pBitmap), pBitmap := pBitmap_copy
		pBitmap_cropped := Gdip_CloneBitmapArea(pBitmap, clip.1, clip.2, clip.3, clip.4,, 1)
		Gdip_DisposeBitmap(pBitmap), pBitmap := pBitmap_cropped
	}'''),
    ('text := LinuxOCR(high_tier ? hbmBitmap_clone : hbmBitmap_clone1)',
     r'''text := LinuxOCR(high_tier ? hbmBitmap_clone : hbmBitmap_clone1)
		text := RegExReplace(text, "i)(\brune)[^a-z0-9]*$", "$1")'''),
])

# Leave a gap after the fifth rune icon and before the right paper edge.
patch('modules/_ocr thread.ahk', [
    (('Floor(poe_client.2 * (13/120)) * 2, yLast + (high_tier ? hClip//2 : 0), Floor(poe_client.2 * (43/160)) * 2, (high_tier ? hClip//2 : hClip)',
      'Floor(poe_client.2 * (13/120)) * 2, yLast + Round(hClip * 0.14), Floor(poe_client.2 * (43/160)) * 2, Round(hClip * 0.61)'),
     'Round(poe_client.2 * (9/80)) * 2, yLast + Round(hClip * 0.14), Round(poe_client.2 * (377/1440)) * 2, Round(hClip * 0.61)'),
    ((r'''If (StrLen(text) <= 5) || !RegExMatch(text, "i)^[\dilo]{1,3}\s*x\s")''',
      'If (StrLen(text) <= 5)'),
     '''text := LinuxRuneReward(text)
		If !text && !high_tier && LinuxRuneRow(pBitmap, wCap*2, yLast, hClip)
			text := "?"
		If !text'''),
])

# Set the text color itself. Wine obscures the numbers with progress controls.
patch('modules/rune-ninja.ahk', [
    ('Gui, %GUI%: Color, % "Purple"\n\tWinSet, TransColor, Purple', 'Gui, %GUI%: Color, 161616'),
    (' 0x200 Right Border BackgroundTrans', ' 0x200 Right Border HWNDpriceLabel'),
    ('Gui, %GUI%: Add, Progress, % "Disabled xp yp wp hp Border cBlack Background" color, 100',
     'GuiControl, %GUI%:+c%color%, %priceLabel%'),
])

# Wine's clipboard can turn both kinds of line break into CRLF. A modifier
# starts at a brace and may span several lines before the next section.
patch('modules/item-checker.ahk', [
    # PoE2 reports shield subtypes separately. Exile UI groups them by base.
    ('If (refresh = 2)\n\t\tReturn\n\n\tIf !vars.poe_version',
     '''If vars.poe_version && !vars.omnikey.poedb[item.class] && db.item_bases.shields.HasKey(item.itembase)
		item.class := "Shields"

	If (refresh = 2)
		Return

	If !vars.poe_version'''),
    ('Iteminfo_Mods2()\n{', '#Include ..\\integration\\linux-iteminfo.ahk\n\nIteminfo_Mods2()\n{'),
    ('clip2 := StrReplace(clip2, "`r`n", "|")\n\n\tLoop, Parse, clip2, |, % " "',
     r'''clip2 := RegExReplace(StrReplace(clip2, "`r"), "\n(?=[ \t]*(?:\{|---))", "|")

	Loop, Parse, clip2, |, % " "'''),
    # When the local database disagrees with the game, retain the actual tier
    # range from the clipboard instead of displaying empty global bounds.
    ('mod_text := (settings.iteminfo.modrolls ? Iteminfo_ModRangeRemove(mod_text) : mod_text) . (tier_override = "conflict" && !(settings.iteminfo.roll_range = 1) ? " (?)" : "")',
     '''use_tier := vars.poe_version && !unique && (tier_override = "conflict") && (settings.iteminfo.roll_range != 1)
			If use_tier
				mod_text := text_check, min_roll := max_roll := ""
			mod_text := settings.iteminfo.modrolls ? Iteminfo_ModRangeRemove(mod_text) : mod_text . (use_tier && valid_rolls ? " [tier]" : "")'''),
    ('Gui, %GUI_name%: Show, % "NA AutoSize x10000 y10000" ;show the GUI outside the monitor',
     'LinuxItemPrepare(iteminfo)\n\tGui, %GUI_name%: Show, % "NA AutoSize x10000 y10000" ;show the GUI outside the monitor'),
])

patch('modules/stash-ninja.ahk', [
    ('Init_stash(refresh := 0)', '#Include ..\\integration\\linux-stash.ahk\n\nInit_stash(refresh := 0)'),
    ('Gui, %GUI_name%: Show, % "NA x" vars.client.x " y" vars.client.y\n\tLLK_Overlay(hwnd_stash',
     'LinuxStashPrepare(hwnd_stash)\n\tGui, %GUI_name%: Show, % "NA x" vars.client.x " y" vars.client.y\n\tLLK_Overlay(hwnd_stash'),
    ('dLimits := (vars.poe_version ? [[1, "", 3],', 'dLimits := (vars.poe_version ? [[0.01, "", 2],'),
    # Reserve rows for the minimum and maximum instead of covering them with the icon.
    ('''Gui, %GUI_name%: Add, Pic, % "xp y" y " BackgroundTrans w" w - 2 " h-1 Border", % "HBitmap:*" vars.pics.stashninja[currencies[limit.3]]
			Gui, %GUI_name%: Add, Progress, % "BackgroundBlack Disabled cBlack xp yp wp hp Border", 100''',
     '''topPad := Blank(limit.2) ? 1 : settings.stash.fHeight2
			bottomPad := Blank(limit.1) ? 1 : settings.stash.fHeight2
			iconSize := Max(1, h - topPad - bottomPad)
			Gui, %GUI_name%: Add, Pic, % "x" x + (w - iconSize)//2 " y" y + topPad " BackgroundTrans w" iconSize " h-1", % "HBitmap:*" vars.pics.stashninja[currencies[limit.3]]
			Gui, %GUI_name%: Add, Progress, % "BackgroundBlack Disabled cBlack x" x " y" y " w" w " h" h, 100'''),
])

# Global profile edits must not change the defaults of individual tabs.
patch('modules/stash-ninja.ahk', [
    ('settings.stash.global_profile := dLimits.Clone()',
     '''settings.stash.global_profile := []
		For index, limits in dLimits
			settings.stash.global_profile.Push(limits.Clone())'''),
    ('If settings.stash.use_global\n\t\t\tFor index, val in settings.stash.global_profile',
     '''saved := ini.settings["active global profile"]
		If settings.stash.global_profile.HasKey(saved) && !Blank(settings.stash.global_profile[saved].3)
			settings.stash.global_profile_active := saved
		Else
			For index, val in settings.stash.global_profile'''),
    ('Else If Blank(array[settings.stash[tab].profile].3)', 'Else If Blank(array[profile].3)'),
    ('settings.stash[tab].profile := profile := A_Index',
     '''profile := A_Index
				If settings.stash.use_global
					settings.stash.global_profile_active := profile
				Else settings.stash[tab].profile := profile'''),
    ('\tsettings.stash.global_profile_active := hotkey, Stash("refresh")\n\t\tElse If !Blank(settings.stash[tab].limits[hotkey].3)',
     r'''{
			If (settings.stash.global_profile_active != hotkey)
				IniWrite, % (settings.stash.global_profile_active := hotkey), % "ini" vars.poe_version "\stash-ninja.ini", settings, active global profile
			Stash("refresh")
		}
		Else If !settings.stash.use_global && !Blank(settings.stash[tab].limits[hotkey].3)'''),
])

# Expedition has a centred row of one logbook and four sagas.
layout_path = app / 'data/global/[stash-ninja] tabs 2.json'
layout = json.loads(layout_path.read_text(encoding='utf-8-sig'))
expedition = layout['expedition']
if expedition[:2] == [[184, 239, 'expedition logbook', 'expedition-logbook'],
                      [0, 0, "aldur's saga", 'aldurs-saga']]:
    expedition[0][0] = 229
    del expedition[1]
if (expedition[0][:2] not in ([229, 239], [230, 240]) or
        [slot[3] for slot in expedition[:5]] != [
            'expedition-logbook', 'medveds-saga', 'voranas-saga', 'uhtreds-saga', 'olroths-saga']):
    sys.exit('Unsupported Expedition stash layout')
layout_path.write_text(json.dumps(layout, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

# Shared fragments appear in several layouts. Update the requested tab by ID,
# including on a cold start, instead of stopping at the first match in vars.stash.
patch('modules/stash-ninja.ahk', [
    ('If !InStr("currency2, breach", tab)', 'If (tab != "currency2") && (vars.poe_version || tab != "breach")'),
    ('(tab = "breach") ? "fragments" : InStr(tab, "currency")',
     '(!vars.poe_version && tab = "breach") ? "fragments" : InStr(tab, "currency")'),
    ('tab := (tab = "breach" || A_Index = 2 ?', 'tab := ((!vars.poe_version && tab = "breach") || A_Index = 2 ?'),
    ('"breach": ["Catalysts", "Fragments"]', '"breach": ["Breach", "Fragments"]'),
    ('"ritual": ["Ritual"], "runes":', '"ritual": ["Ritual", "Fragments"], "runes":'),
    ('"delirium": ["Delirium", "Fragments", "Ritual"]', '"delirium": ["Delirium", "Fragments"]'),
    # poe.ninja lists the four Expedition sagas under Ritual.
    ('"expedition": ["Expedition", "Verisium"]', '"expedition": ["Expedition", "Verisium", "Ritual"]'),
    ('"timestamp": ini.expedition.timestamp, "league": ini.expedition.league',
     '"timestamp": (ini.expedition.HasKey("medveds-saga") ? ini.expedition.timestamp : ""), "league": ini.expedition.league'),
    (('check := LLK_HasVal(vars.stash, val.id,,,, 1), name := LLK_HasVal(vars.stash[check], val.id,,,, 1), trend := ""',
      '''scoped := vars.poe_version && RegExMatch(tab, "^(breach|ritual|delirium|fragments)$")
			check := scoped ? tab : LLK_HasVal(vars.stash, val.id,,,, 1)
			name := LLK_HasVal(vars.stash[check], val.id,,,, 1), trend := ""'''),
     '''scoped := vars.poe_version && RegExMatch(tab, "^(breach|ritual|delirium|fragments|expedition|abyss)$")
			check := scoped ? tab : LLK_HasVal(vars.stash, val.id,,,, 1)
			name := LLK_HasVal(vars.stash[check], val.id,,,, 1), trend := ""'''),
    ('If !vars.poe_version\n\t\t\tvars.stash.divcards :=',
     '''If vars.poe_version && !ini.ritual.HasKey("head-of-the-king")
			vars.stash.ritual.timestamp := ""
		If !vars.poe_version
			vars.stash.divcards :='''),
])

patch('modules/omni-key.ahk', [
    ('ClipWait, 0.1\n\n\tIf Clipboard',
     '''ClipWait, 0.1

	; Empty slots do not supply item text. A short press still runs the usual action.
	If vars.poe_version && settings.features.stash && (settings.general.input_method = 1)
	{
		MouseGetPos, sx, sy
		If LLK_IsBetween(sx, vars.client.x, vars.client.x + vars.stash.width)
		&& LLK_IsBetween(sy, vars.client.y + vars.client.h / 8, vars.client.y + vars.client.h * 0.74)
		&& (stashTab := LinuxStashTab())
		{
			KeyWait, % vars.omnikey.hotkey, T0.15
			If ErrorLevel
			{
				LinuxStashOpen(stashTab)
				Omni_Release()
				Return
			}
		}
	}

	If Clipboard'''),
    ('Stash(check)\n\t\t\t\tReturn', 'LinuxStashOpen(check)\n\t\t\t\tReturn'),
])

patch('modules/hotkeys.ahk', [
    ('#If vars.hwnd.stash.main && WinExist("ahk_id " vars.hwnd.stash.main) && InStr(vars.stash.hover, "tab_")',
     '''#If LinuxStashHeader()
~LButton Up::
~WheelUp::
~WheelDown::
SetTimer, LinuxStashSwitch, -220
Return

#If vars.hwnd.stash.main && WinExist("ahk_id " vars.hwnd.stash.main) && InStr(vars.stash.hover, "tab_")'''),
])

# Hovering an unpriced slot must not hide the other price labels.
patch('Exile UI.ahk', [
    ('If !stashhover.exact ||', '''If vars.stash.resetHover
			stashhover := {}, vars.stash.resetHover := 0
		If !stashhover.exact ||'''),
    # The Sac takes two rows and columns. The King's Head takes two columns.
    ('''If LLK_IsBetween(vars.general.xMouse, x1, x2) && LLK_IsBetween(vars.general.yMouse, y1, y2)
				{
					stashhover :=''',
     '''If vars.poe_version && ((tab = "breach" && val.ID = "breachlord-sac") || (tab = "ritual" && val.ID = "head-of-the-king"))
				{
					x1 -= box//2, x2 += box//2
					If (tab = "breach")
						y1 -= box
				}
				If LLK_IsBetween(vars.general.xMouse, x1, x2) && LLK_IsBetween(vars.general.yMouse, y1, y2)
				{
					stashhover :='''),
    ('vars.stash.hover := item, Stash("refresh")',
     '''vars.stash.hover := (InStr(item, "tab_") || vars.hwnd.stash.HasKey(item)) ? item : ""
					Stash("refresh")'''),
])

patch('modules/hotkeys.ahk', [
    ('#IfWinActive ahk_group poe_window\n\n#IfWinActive ahk_group poe_ahk_window',
     '#Include ..\\integration\\linux-favours.ahk\n\n#IfWinActive ahk_group poe_window\n\n#IfWinActive ahk_group poe_ahk_window'),
    ('Hotkeys_ESC()\n{\n\tlocal\n\tglobal vars, settings\n',
     'Hotkeys_ESC()\n{\n\tlocal\n\tglobal vars, settings\n\tLinuxFavoursClose()\n'),
])

# Wine paints WS_EX_COMPOSITED AHK controls with corrupt backgrounds/text.
# Retain layered-window transparency, but let Wine paint child controls normally.
for path in app.rglob('*.ahk'):
    text = path.read_text(encoding='utf-8-sig')
    if '+E0x02000000' in text or '+E0x00080000' in text:
        path.write_text(text.replace('+E0x02000000', '').replace('+E0x00080000', ''), encoding='utf-8-sig')


# PoE 2 Runes pages share the same folder setting and use the local market snapshot.
layout_path = app / 'data/global/[stash-ninja] tabs 2.json'
layout = json.loads(layout_path.read_text(encoding='utf-8-sig'))
layout.update(json.loads(Path(__file__).with_name('stash-runes.json').read_text()))
layout_path.write_text(json.dumps(layout, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
patch('modules/stash-ninja.ahk', [
    ('"soulcores": [20, Round(height/80)]', '"ancientaugments": [20, Round(height/80)], "soulcores": [20, Round(height/80)]'),
    ('\t\tEnvSub, now, timestamp, Minutes', '\t\tIf vars.poe_version && LinuxRunePrices(mode = "refresh" ? vars.stash.active : mode, league_ID)\n\t\t\tBreak\n\t\tEnvSub, now, timestamp, Minutes'),
    ('|| test || InStr(item, "tab_")', '|| test || (val.missing && profile = 1) || InStr(item, "tab_")'),
    (': (lType = 4) ? val.trend[val.trend.MaxIndex()] : price) " "', ': val.missing ? "?" : (lType = 4) ? val.trend[val.trend.MaxIndex()] : price) " "'),
    ('\t\t\t\tvars.hwnd.stash[item] := hwnd', '\t\t\t\tIf val.missing\n\t\t\t\t\tContinue\n\t\t\t\tvars.hwnd.stash[item] := hwnd'),
    ('"idols": ["Idols"]', '"idols": ["Idols"], "ancientaugments": ["Abyss", "SoulCores", "Runes", "Idols"]'),
    ('|expedition|abyss)$"', '|expedition|abyss|ancientaugments|soulcores|idols)$"'),
    ('vars.stash[check][name].prices := StrSplit(price,', 'vars.stash[check][name].missing := 0, vars.stash[check][name].prices := StrSplit(price,'),
])
patch('modules/settings menu.ahk', [
    ('["runes1", "runes2", "soulcores", "idols"]', '["runes1", "runes2", "soulcores", "idols", "ancientaugments"]'),
])
ui_path = app / 'data/english/UI.txt'
ui = ui_path.read_text(encoding='utf-8')
if 'm_stash_ancientaugments' not in ui:
    line = next(line for line in ui.splitlines() if 'm_stash_idols' in line)
    ui_path.write_text(ui.replace(line, line + '\n\t\tm_stash_ancientaugments\t\t=\t"ancient augments"'), encoding='utf-8')

patch('modules/hotkeys.ahk', [('\tLinuxFavoursClose()\n', '\tLinuxFavoursClose()\n\tIf vars.hwnd.settings.main && WinActive("ahk_id " vars.hwnd.settings.main)\n\t{\n\t\tKeyWait, ESC\n\t\tSettings_menuClose()\n\t\tReturn\n\t}\n')])


# Bind the item to its F1 menu before the user clicks the external link.
patch('modules/omni-key.ahk', [
    ('Omni_ContextMenu()\n{', '#Include ..\\integration\\linux-craft.ahk\n\nOmni_ContextMenu()\n{'),
    ('\tIteminfo(2)\n\titem := vars.omnikey.item, clip := vars.omnikey.clipboard',
     '\tIteminfo(2)\n\tvars.omnikey.item.craftPaste := Clipboard\n\titem := vars.omnikey.item, clip := vars.omnikey.clipboard'),
    ('\t\t\t\t\tControlGetPos,,, w4,,, % "ahk_id " hwnd2',
     '\t\t\t\t\tvars.omni_context.craftPaste := item.craftPaste\n\t\t\t\t\tControlGetPos,,, w4,,, % "ahk_id " hwnd2'),
    ('\t\tRun, % "https://www.craftofexile.com/?game=poe" (vars.poe_version ? "2" : "1")',
     '''	{
		url := LinuxCraftURL(vars.omni_context.craftPaste, vars.poe_version)
		If url
		{
			Run, % url,, UseErrorLevel
			If ErrorLevel
				LLK_ToolTip("Could not open Craft of Exile", 2,,,, "Red")
		}
		Else LLK_ToolTip("Hover the item and press F1 again", 2,,,, "Red")
	}'''),
])


# Wine draws the picture and progress control over the layout selector.
# Keep the native 1/2 selection and 3 paging logic with a readable label.
patch('modules/act-decoder.ahk', [
    ('\t\tIf InStr(check, "helppanel")',
     '''		If (check = "more")
			Return Actdecoder_ZoneLayouts("*SC004")
		If InStr(check, "helppanel")'''),
    ('\t\t\tpBitmap := Gdip_CreateBitmapFromFile(A_LoopFilePath), Gdip_GetImageDimension(pBitmap, width, height)',
     '''			If vars.poe_version && selection && (count > 2) && !xFile
			{
				vars.actdecoder.loaded.Push("")
				If (count = 3)
				{
					keyName := settings.actdecoder.hotkey ? settings.actdecoder.hotkey : "Tab"
					Gui, %GUI_name%: Font, s12 Bold cFFCC78, Segoe UI
					Gui, %GUI_name%: Add, Text, % "Border HWNDhwnd Center 0x200 h30 w" Max(196, new_width) . style, % (mode = 2 ? keyName " + " : "") "3   More layouts"
					vars.hwnd.actdecoder.more := hwnd
					Gui, %GUI_name%: Font, % "s" settings.general.fSize + 4 " Bold cWhite", % vars.system.font
				}
				Continue
			}
			pBitmap := Gdip_CreateBitmapFromFile(A_LoopFilePath), Gdip_GetImageDimension(pBitmap, width, height)'''),
    ('Gui, %GUI_name%: Color, % "Green"', 'Gui, %GUI_name%: Color, % (vars.poe_version ? "Black" : "Green")'),
    ('"Border HWNDhwnd xp+" (selection && count > 2 && !xFile ? 1 : 0)',
     '"Border HWNDhwnd " (vars.poe_version && !hidden ? "x+2" : "xp+" (selection && count > 2 && !xFile ? 1 : 0))'),
])
patch('modules/hotkeys.ahk', [
    ('#If vars.actdecoder.tab\n*SC002::',
     '#If vars.actdecoder.tab && WinActive("ahk_group poe_ahk_window") && GetKeyState(settings.actdecoder.hotkey ? settings.actdecoder.hotkey : vars.hotkeys.tab, "P")\n*SC002::'),
])

# Wine paints the disabled progress bar on top of the map name.
patch('modules/map tracker.ahk', [
    ('xp yp wp hp Disabled Vertical Range0-500 BackgroundBlack cGreen HWNDhwnd',
     'xp yp wp hp Disabled Range0-500 BackgroundBlack cGreen HWNDhwnd'),
    ('\tWinGetPos,,, w, h, ahk_id %maptracker%\n\txPos := Blank(settings.maptracker.xCoord)',
     '\tWinGetPos,,, w, h, ahk_id %maptracker%\n\tGuiControl, %GUI_name%:Move, % vars.hwnd.maptracker.delbar, % "y" (Ceil(settings.maptracker.fHeight * 1.25) - 3) " h3"\n\txPos := Blank(settings.maptracker.xCoord)'),
])

print('Applied Exile UI Wine startup, OCR, hotkey and painting fixes.')

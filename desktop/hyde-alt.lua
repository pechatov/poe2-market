local function unbind(combo)
    hl.unbind(combo)
end

local function exec(command)
    return hl.dsp.exec_cmd(command)
end
-- HyDE's Lua port of the alt-tab release binds omitted `non_consuming = true`
-- (the legacy `bindntr` included `n`), causing Hyprland to consume Alt_L/Alt_R
-- key-up events. In XWayland/Wine (e.g. Path of Exile 2), missing KeyRelease
-- desyncs Alt state and breaks subsequent Alt presses.
unbind("ALT + ALT_R")
unbind("ALT + ALT_L")
hl.bind("ALT + ALT_R", exec(hyde.sh.altab("--apply")), {
    description = "[Window Management|alt-tab window switcher] switch",
    release = true,
    transparent = true,
    non_consuming = true,
})
hl.bind("ALT + ALT_L", exec(hyde.sh.altab("--apply")), {
    description = "[Window Management|alt-tab window switcher] switch",
    release = true,
    transparent = true,
    non_consuming = true,
})

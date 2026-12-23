local function rule(config)
    hl.window_rule(config)
end
rule({
    name = "user_path_of_exile_title_workspace",
    match = {title = [[^(Path of Exile 2)$]]},
    workspace = "5 silent",
})
rule({
    name = "user_path_of_exile_initial_title_workspace",
    match = {initial_title = [[^(Path of Exile 2)$]]},
    workspace = "5 silent",
})

-- Path of Exile 2 + Exile UI run in a shared 3440x1440 Wine virtual desktop
-- directly on host XWayland so Exiled Exchange 2 shares the same X11 server.
rule({
    name = "poe2_exile_ui_workspace",
    match = {initial_title = [[^(ExileUI.*|Path of Exile 2)$]]},
    workspace = "5 silent",
    fullscreen = true,
    no_blur = true,
    no_shadow = true,
    no_dim = true,
    no_anim = true,
    border_size = 0,
    rounding = 0,
    opacity = "1.0 override 1.0 override 1.0 override",
    opaque = true,
})

-- Exiled Exchange 2 transparent XWayland overlay over Path of Exile 2.
rule({
    name = "exiled_exchange_2_overlay",
    match = {class = [[^([Ee]xiled[- ][Ee]xchange[- ]2)$]]},
    workspace = "5 silent",
    float = true,
    pin = true,
    move = {0, 0},
    size = {2752, 1152},
    min_size = {2752, 1152},
    max_size = {2752, 1152},
    no_max_size = true,
    no_blur = true,
    no_shadow = true,
    no_dim = true,
    no_anim = true,
    decorate = false,
    border_size = 0,
    rounding = 0,
    no_initial_focus = true,
    opacity = "1.0 override 1.0 override 1.0 override",
    opaque = false,
})

-- electron-overlay-window calls setBounds() right after mapping, which can cause
-- Hyprland to re-center/shrink the floating XWayland overlay inside the monitor.
-- Snap it back to exact full-monitor coordinates (2752x1152 logical = 3440x1440 physical).
local function align_exiled_exchange_overlay(win)
    if win == nil then
        return
    end
    local class = (win.class or ""):lower()
    if class ~= "exiled-exchange-2" and win.class ~= "Exiled Exchange 2" then
        return
    end
    local addr = "address:" .. win.address
    local function snap()
        if hl.get_window(addr) == nil then
            return
        end
        hl.dispatch(hl.dsp.window.resize({window = addr, exact = true, x = 2752, y = 1152}))
        hl.dispatch(hl.dsp.window.move({window = addr, exact = true, x = 0, y = 0}))
    end
    snap()
    hl.timer(snap, {type = "oneshot", timeout = 80})
    hl.timer(snap, {type = "oneshot", timeout = 300})
end

hl.on("window.open", align_exiled_exchange_overlay)
local function exec(command)
    return hl.dsp.exec_cmd(command)
end
-- Deliver F2 to Exile UI via local request while PoE2 / ExileUI is focused
-- so compositor or Wine input hooks cannot swallow it.
local exile_settings_key = hl.bind("F2", exec([[$HOME/.local/bin/poe2-exile-ui --settings]]), {
    description = "[Games|Path of Exile 2] Exile UI settings",
    dont_inhibit = true,
    allow_input_capture = true,
})
local function is_poe2_window(window)
    if window == nil then
        return false
    end
    local title = window.title or ""
    local class = window.class or ""
    return title:match("^ExileUI") ~= nil
        or title == "Path of Exile 2"
        or class == "steam_app_2694490"
end

local function is_exiled_exchange_window(window)
    if window == nil then
        return false
    end
    local class = window.class or ""
    return class:lower() == "exiled-exchange-2" or class == "Exiled Exchange 2"
end

local function refresh_poe2_keys(window)
    local poe2_active = is_poe2_window(window)
    local ee2_active = is_exiled_exchange_window(window)
    exile_settings_key:set_enabled(poe2_active or ee2_active)
end

hl.on("window.active", refresh_poe2_keys)
refresh_poe2_keys(hl.get_active_window())

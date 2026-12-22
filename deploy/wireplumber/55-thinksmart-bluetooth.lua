-- Place in ~/.config/wireplumber/bluetooth.lua.d/55-thinksmart-bluetooth.lua
-- Runs AFTER 50-bluez-config.lua and BEFORE 90-enable-all.lua on WirePlumber 0.4.x.
-- Restricts BlueZ to A2DP playback roles (excludes HFP/HSP headset mic profiles)
-- and disables bluez_input.* nodes so connecting a Bluetooth speaker never hijacks
-- the built-in 2ch DMIC source or downgrades audio to mono 8/16 kHz SCO.

bluez_monitor.properties = bluez_monitor.properties or {}
bluez_monitor.properties["bluez5.roles"] = "[ a2dp_sink a2dp_source ]"

bluez_monitor.rules = bluez_monitor.rules or {}
table.insert(bluez_monitor.rules, {
  matches = {
    { { "node.name", "matches", "bluez_input.*" } },
  },
  apply_properties = {
    ["node.disabled"] = true,
  },
})

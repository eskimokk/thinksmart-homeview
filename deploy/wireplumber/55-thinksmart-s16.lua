-- Place in ~/.config/wireplumber/main.lua.d/55-thinksmart-s16.lua
-- IMPORTANT (WirePlumber 0.4.x load order):
--   50-alsa-config.lua -> 51-cd18781y-alsa.lua -> 55-thinksmart-s16.lua -> 90-enable-all.lua
--   Any file numbered >= 90 (such as upstream 99-cd18781y-alsa.lua) executes AFTER
--   90-enable-all.lua has already called alsa_monitor.enable() and is silently ignored!
--
-- Fixes node.name mismatch on newer UCM2 (HiFi__Speaker__sink / HiFi__Microphone__source),
-- forces S16LE / 48 kHz / 2ch (S24 is near-silent on TAS5782M & distorts DMIC capture),
-- disables ALSA mmap (required by Qualcomm q6asm-dai), and disables speaker idle suspend
-- so TAS5782M doesn't swallow short wake acks during its ~546-650 ms warmup.

alsa_monitor.rules = alsa_monitor.rules or {}

table.insert(alsa_monitor.rules, {
  matches = {
    { { "device.name", "equals", "alsa_card.platform-c051000.sound-card" } },
  },
  apply_properties = {
    ["api.alsa.use-acp"] = true,
    ["api.alsa.use-ucm"] = true,
    ["api.acp.auto-profile"] = true,
    ["api.acp.auto-port"] = true,
    ["api.alsa.disable-mmap"] = true,
  },
})

table.insert(alsa_monitor.rules, {
  matches = {
    { { "node.name", "matches", "alsa_output.platform-c051000.*" } },
  },
  apply_properties = {
    ["api.alsa.disable-mmap"] = true,
    ["node.pause-on-idle"] = false,
    ["session.suspend-timeout-seconds"] = 0,
    ["audio.format"] = "S16LE",
    ["audio.rate"] = 48000,
    ["audio.channels"] = 2,
  },
})

table.insert(alsa_monitor.rules, {
  matches = {
    { { "node.name", "matches", "alsa_input.platform-c051000.*" } },
  },
  apply_properties = {
    ["api.alsa.disable-mmap"] = true,
    ["audio.format"] = "S16LE",
    ["audio.rate"] = 48000,
    ["audio.channels"] = 2,
  },
})

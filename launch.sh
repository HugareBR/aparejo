#!/bin/bash
# Run in front of every game by launchers that support plugin wrappers (Armada OS: "armada" in plugin.json).
# Loads the MangoHud layer in games that have an Aparejo profile; every other game starts untouched.

appid=0
for id in "$STEAM_COMPAT_APP_ID" "$SteamAppId"; do
    if [[ $id =~ ^[1-9][0-9]*$ ]]; then appid=$id; break; fi
done
# a non-Steam game only has its 64-bit id: the app id is the upper half
if [[ $appid == 0 && $SteamGameId =~ ^[1-9][0-9]*$ ]]; then
    appid=$(( (SteamGameId >> 32) & 0xffffffff ))
fi

here=$(cd -- "${BASH_SOURCE[0]%/*}" && pwd)
conf="${here%/*/*}/settings/${here##*/}/mangohud/$appid.conf"
if [[ -r $conf ]]; then
    export MANGOHUD="${MANGOHUD-1}"
    export MANGOHUD_CONFIGFILE="$conf"  # always: Steam's environment has the one of its own overlay
fi

exec "$@"
